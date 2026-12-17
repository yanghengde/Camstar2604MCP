from io import BytesIO
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from core import chat_tables
from web import routes


def test_excel_exports(tmp_path, monkeypatch):
    store = chat_tables.TableStore(tmp_path / "tables.db")
    monkeypatch.setattr(chat_tables, "STORE", store)
    monkeypatch.setattr(routes, "ENABLE_CHAT_TABLES", True)
    monkeypatch.setattr(routes, "CAMSTAR_USERNAME", "demo")
    monkeypatch.setattr(routes, "user_memories", {"demo": {"sessions": {"s": {}}}})
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    user = dict(username="demo", session_id="s")
    meta = store.save("demo", "s", "call", dict(
        title="工艺规格", columns=[dict(key="n", label="编号"), dict(key="qty", label="数量")],
        rows=[dict(n=f"{i:04}", qty=i) for i in range(48)]))
    url = f"/api/chat/tables/{meta['id']}/export"
    assert client.get(url, params=user).headers["content-type"].startswith("text/csv")
    params = dict(**user, format="xlsx", sort_by="qty", sort_dir="desc")
    response = client.get(url, params=params, headers={"X-Export-Question": quote("列出所有工艺规格信息")})
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet["A1"].value == "查询问题：列出所有工艺规格信息  ·  工艺规格"
    assert sheet["A2"].value == "编号" and sheet.auto_filter.ref == "A2:B50"
    assert sheet.max_row == 50 and sheet["A3"].value == "0047"
    assert sheet["B50"].value == 0 and sheet.freeze_panes == "A3"
    filtered = client.get(url, params=dict(**params, q="0047"))
    sheet = load_workbook(BytesIO(filtered.content)).active
    assert sheet.max_row == 3 and "表内筛选：0047" in sheet["A1"].value
    path = "/api/chat/answer-table/export"
    body = dict(**user, question="请帮我查询工单 001", rows=[["编号", "备注"], ["001", "=1+1"]])
    sheet = load_workbook(BytesIO(client.post(path, json=body).content)).active
    assert sheet["A1"].value == "查询问题：查询工单 001"
    assert sheet["A3"].value == "001" and sheet["B3"].data_type == "s"
    assert client.post(path, json=dict(body, session_id="other")).status_code == 404


def test_workbook_all_rows_mixed_tables_and_session_isolation(tmp_path, monkeypatch):
    store = chat_tables.TableStore(tmp_path / "multi.db")
    monkeypatch.setattr(chat_tables, "STORE", store)
    monkeypatch.setattr(routes, "ENABLE_CHAT_TABLES", True)
    monkeypatch.setattr(routes, "CAMSTAR_USERNAME", "demo")
    monkeypatch.setattr(routes, "user_memories", {"demo": {"sessions": {"s": {}, "other": {}}}})
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    sheets = []
    for i, count in enumerate([12, 48]):
        meta = store.save("demo", "s", str(i), dict(
            title="工艺/清单", columns=[dict(key="n", label="编号")],
            rows=[dict(n=f"{j:04}") for j in range(count)], complete=i == 0))
        sheets.append({"table_id": meta["id"]})
    sheets.append(dict(title="分析", rows=[["名称", "说明"], ["001", "=1+1"]]))
    body = dict(username="demo", session_id="s", question="查询路线和规格", sheets=sheets)
    url = "/api/chat/tables/workbook"
    response = client.post(url, json=body)
    assert response.status_code == 200
    book = load_workbook(BytesIO(response.content))
    assert book.sheetnames == ["工艺_清单", "工艺_清单 (2)", "分析"]
    assert [s.max_row for s in book] == [14, 50, 3]
    assert all("查询路线和规格" in s["A1"].value and s.freeze_panes == "A3" for s in book)
    assert "部分结果" in book.worksheets[1]["A1"].value
    assert book.worksheets[1]["A50"].value == "0047"
    assert book["分析"]["B3"].data_type == "s"
    assert client.post(url, json=dict(body, session_id="other")).status_code == 404
    assert client.post(url, json=dict(body, sheets=sheets + [{"table_id": "0"*32}])).status_code == 404
    assert client.post(url, json=dict(body, sheets=[{}])).status_code == 422
