"""freee「エクセルインポート」（振替伝票データ）用の xlsx 出力.

1シート目の1行目を見出し、2行目以降を仕訳とし、借方と貸方を別の列に分けて出力する。
どの列を何として読み込むかは freee の画面で指定するため、値の無い任意列は出力しない。
"""

from __future__ import annotations

import io
import re
import sqlite3
from datetime import date
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .freee_csv import select_entries
from .tax import normalize_tax_name

SHEET_NAME = "振替伝票データ"
DESCRIPTION_MAX = 1024  # freee の摘要の上限

REQUIRED = ["伝票番号", "日付", "借方勘定科目", "借方税区分", "借方金額", "借方税額",
            "貸方勘定科目", "貸方税区分", "貸方金額", "貸方税額"]
HEADERS = [
    "伝票番号", "日付",
    "借方勘定科目", "借方税区分", "借方金額", "借方税額", "借方取引先", "借方品目", "借方メモタグ",
    "貸方勘定科目", "貸方税区分", "貸方金額", "貸方税額", "貸方取引先", "貸方品目", "貸方メモタグ",
    "摘要",
]
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _text(value: Any) -> str:
    return _ILLEGAL.sub("", str(value or "")).strip()


def _group(entry: dict[str, Any]) -> str:
    return entry.get("group_key") or f"id:{entry['id']}"


def _side(entry: dict[str, Any], side: str, prefix: str) -> dict[str, Any]:
    account = entry.get(f"{side}_account")
    if not account:
        return {}
    return {
        f"{prefix}勘定科目": account,
        f"{prefix}税区分": normalize_tax_name(entry.get(f"{side}_tax_category")),
        f"{prefix}金額": entry.get(f"{side}_amount") or 0,
        # 空欄だと 0 円で登録されることがあるため、対象外でも 0 を明示する
        f"{prefix}税額": entry.get(f"{side}_tax_amount") or 0,
        f"{prefix}取引先": _text(entry.get(f"{side}_partner")),
        f"{prefix}品目": _text(entry.get(f"{side}_item")),
        f"{prefix}メモタグ": _text(entry.get(f"{side}_memo")),
    }


def _description(entry: dict[str, Any]) -> str:
    parts = [_text(entry.get(k)) for k in ("description", "debit_note", "credit_note")]
    return " ".join(dict.fromkeys(p for p in parts if p))[:DESCRIPTION_MAX]


def collect(conn: sqlite3.Connection, *, include_imported: bool = False, **period: Any) -> dict[str, Any]:
    """出力対象の仕訳と、取込前に確認すべき点をまとめる."""
    found = select_entries(conn, **period)
    # external_id は freee の取引ID。freee に既にある仕訳なので、戻すと二重計上になる
    entries = found if include_imported else [e for e in found if not e["external_id"]]

    totals: dict[str, list[int]] = {}
    slip_no: dict[str, int] = {}
    first: dict[str, dict[str, Any]] = {}
    for e in entries:
        g = _group(e)
        t = totals.setdefault(g, [0, 0])
        t[0] += e["debit_amount"] if e["debit_account"] else 0
        t[1] += e["credit_amount"] if e["credit_account"] else 0
        slip_no[g] = min(slip_no.get(g, e["id"]), e["id"])
        first.setdefault(g, e)
    unbalanced = [
        {"id": slip_no[g], "date": first[g]["date"], "debit": d, "credit": c}
        for g, (d, c) in totals.items() if d != c
    ]
    accounts = sorted({e[k] for e in entries for k in ("debit_account", "credit_account") if e[k]})
    return {
        "entries": entries,
        "slip_no": slip_no,
        "count": len(entries),
        "excluded_imported": len(found) - len(entries),
        "debit_total": sum(d for d, _ in totals.values()),
        "credit_total": sum(c for _, c in totals.values()),
        "unbalanced": unbalanced,
        "adjustments": sum(1 for e in entries if e["adjustment_flag"]),
        "accounts": accounts,
    }


def export_xlsx(conn: sqlite3.Connection, *, include_imported: bool = False, **period: Any) -> bytes:
    data = collect(conn, include_imported=include_imported, **period)
    # 同じ伝票の行が離れないよう、伝票ごとに並べる
    slip_date: dict[str, str] = {}
    for e in data["entries"]:
        slip_date.setdefault(_group(e), e["date"])
    entries = sorted(data["entries"], key=lambda e: (slip_date[_group(e)], data["slip_no"][_group(e)], e["line_no"], e["id"]))
    rows = [
        {
            "伝票番号": data["slip_no"][_group(e)],
            "日付": date.fromisoformat(e["date"]),
            **_side(e, "debit", "借方"),
            **_side(e, "credit", "貸方"),
            "摘要": _description(e),
        }
        for e in entries
    ]
    headers = [h for h in HEADERS if h in REQUIRED or any(r.get(h) for r in rows)]

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    ws.append(headers)
    for r, row in enumerate(rows, start=2):
        for c, h in enumerate(headers, start=1):
            value = row.get(h)
            if value is None or value == "":
                continue
            cell = ws.cell(row=r, column=c, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # "=" で始まる文字列を数式にしない
            elif h == "日付":
                cell.number_format = "yyyy/mm/dd"
            elif h != "伝票番号":
                cell.number_format = "#,##0"
    for c, h in enumerate(headers, start=1):
        ws.cell(row=1, column=c).font = Font(bold=True)
        ws.column_dimensions[get_column_letter(c)].width = 40 if h == "摘要" else 16
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
