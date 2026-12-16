from io import BytesIO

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
    response = client.get(url, params=params)
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet.max_row == 49 and sheet["A2"].value == "0047"
    assert sheet["B49"].value == 0 and sheet.freeze_panes == "A2"
    filtered = client.get(url, params=dict(**params, q="0047"))
    assert load_workbook(BytesIO(filtered.content)).active.max_row == 2
    path = "/api/chat/answer-table/export"
    body = dict(**user, rows=[["编号", "备注"], ["001", "=1+1"]])
    sheet = load_workbook(BytesIO(client.post(path, json=body).content)).active
    assert sheet["A2"].value == "001" and sheet["B2"].data_type == "s"
    assert client.post(path, json=dict(body, session_id="other")).status_code == 404
