import io
import zipfile
from datetime import datetime

from openpyxl import load_workbook

from app.db import get_conn
from app.freee_csv import import_csv
from tests.conftest import SAMPLE_CSV

URL = "/api/export/freee-excel"


def add(client, **kw):
    body = {"date": "2026-09-01", "debit_account": "消耗品費", "debit_amount": 11000, "credit_account": "事業主借", **kw}
    r = client.post("/api/entries", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def sheet(client, **params):
    r = client.get(URL, params={"year": 2026, **params})
    assert r.status_code == 200
    assert r.headers["content-disposition"] == 'attachment; filename="freee_import_2026.xlsx"'
    rows = list(load_workbook(io.BytesIO(r.content)).worksheets[0].iter_rows(values_only=True))
    return rows[0], [dict(zip(rows[0], row)) for row in rows[1:]]


def test_one_row_per_entry(client):
    e = add(client, description="インク", debit_note="自宅用", debit_partner="文具店")
    header, rows = sheet(client)
    assert rows == [{
        "伝票番号": e["id"], "日付": datetime(2026, 9, 1),
        "借方勘定科目": "消耗品費", "借方税区分": "課対仕入10%", "借方金額": 11000, "借方税額": 1000, "借方取引先": "文具店",
        "貸方勘定科目": "事業主借", "貸方税区分": "対象外", "貸方金額": 11000, "貸方税額": 0,
        "摘要": "インク 自宅用",
    }]
    assert "借方品目" not in header  # 値の無い任意列は出さない


def test_entries_already_in_freee_are_excluded(client):
    with get_conn() as conn:
        import_csv(conn, SAMPLE_CSV.read_text(encoding="utf-8"))
    add(client)
    assert len(sheet(client)[1]) == 1
    assert len(sheet(client, include_imported=True)[1]) == 34
    check = client.get(f"{URL}/check", params={"year": 2026}).json()
    assert (check["count"], check["excluded_imported"], check["debit_total"]) == (1, 33, 11000)


def test_compound_entry_shares_slip_number_and_balances(client):
    a = add(client, debit_amount=1000, credit_amount=1500)
    add(client, debit_amount=999)
    b = add(client, date="2026-09-01", debit_amount=500, credit_account=None)
    with get_conn() as conn:
        conn.execute("UPDATE entries SET group_key='g', line_no=1 WHERE id=?", (a["id"],))
        conn.execute("UPDATE entries SET group_key='g', line_no=2, credit_amount=0 WHERE id=?", (b["id"],))
    _, rows = sheet(client)
    assert [r["伝票番号"] for r in rows] == [a["id"], a["id"], a["id"] + 1]
    assert rows[1]["貸方勘定科目"] is None and rows[1]["貸方金額"] is None
    assert client.get(f"{URL}/check", params={"year": 2026}).json()["unbalanced"] == []


def test_unbalanced_entry_is_reported(client):
    e = add(client, debit_amount=1000, credit_amount=900)
    check = client.get(f"{URL}/check", params={"year": 2026}).json()
    assert check["unbalanced"] == [{"id": e["id"], "date": "2026-09-01", "debit": 1000, "credit": 900}]


def test_text_starting_with_equal_is_not_a_formula(client):
    add(client, description="=1+1")
    r = client.get(URL, params={"year": 2026})
    ws = load_workbook(io.BytesIO(r.content)).worksheets[0]
    cell = [c for c in ws[2] if c.value == "=1+1"][0]
    raw = zipfile.ZipFile(io.BytesIO(r.content)).read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in raw and cell.column == ws.max_column


def test_empty_period(client):
    assert sheet(client)[1] == []
