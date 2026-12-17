"""Tests for SQL pushdown aggregation, step_execution_history template, and chat_tables."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.tool_routing import select_tools
from core import chat_tables, read_catalog as c, read_plan as p
from core.tool_catalog import TOOL_POLICIES
from tools import read_orchestration as t, read_templates as templates


def _meta(dataset_name):
    defn = c.DATASETS[dataset_name]
    return {
        "content": {
            "dataset": dataset_name,
            "table": defn["table"],
            "schema": "dbo",
            "key": defn["key"],
            "columns": {f: {"DATA_TYPE": "nvarchar", "DATETIME_PRECISION": None} for f in defn["fields"]},
        },
        "schema_digest": "deadbeef",
        "cached": True,
    }


def test_workflow_steps_dataset_and_sql_aggregate_pushdown(monkeypatch):
    monkeypatch.setattr(c, "dataset_metadata", AsyncMock(side_effect=lambda name, refresh=False: _meta(name)))
    queries = []

    async def fake_sql(sql):
        queries.append(sql)
        if "FROM [dbo].[WorkflowStep]" in sql:
            return [{"WorkflowStepId": "00074e800000004d", "WorkflowStepName": "010-CELL-INSP"}]
        if "COUNT(DISTINCT [ContainerId])" in sql:
            return [{
                "TxnTypeName": "Start",
                "total_txns": "80",
                "distinct_containers": "80",
                "earliest": "2026-10-03T13:21:58.583",
            }]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(c, "sql_rows", fake_sql)
    plan = {
        "version": 1,
        "steps": [
            {
                "id": "ws",
                "op": "dataset",
                "dataset": "workflow_steps",
                "fields": ["WorkflowStepId", "WorkflowStepName"],
                "filters": [{"field": "WorkflowStepName", "operator": "eq", "value": "010-CELL-INSP"}],
            },
            {
                "id": "agg",
                "op": "aggregate",
                "dataset": "history",
                "filters": [
                    {"field": "WorkflowStepId", "operator": "in", "value": {"$ref": "ws#/data", "column": "WorkflowStepId"}},
                    {"field": "ReversalStatus", "operator": "eq", "value": 1},
                ],
                "group_by": ["TxnTypeName"],
                "metrics": {
                    "total_txns": {"op": "count"},
                    "distinct_containers": {"op": "distinct_count", "field": "ContainerId"},
                    "earliest": {"op": "min", "field": "TxnDateGMT"},
                },
                "order_by": "total_txns",
                "descending": True,
                "limit": 20,
            },
        ],
        "output": {"summary": {"$ref": "agg#/data"}},
    }
    res = asyncio.run(p.run(plan))
    assert res["complete"] is True
    assert res["output"]["summary"][0]["distinct_containers"] == "80"
    assert any("COUNT(DISTINCT [ContainerId]) AS [distinct_containers]" in q for q in queries)
    assert any("GROUP BY [TxnTypeName]" in q for q in queries)


def test_aggregate_step_rejects_unreviewed_field_and_bad_alias():
    bad_field = {
        "version": 1,
        "steps": [{
            "id": "agg",
            "op": "aggregate",
            "dataset": "history",
            "metrics": {"cnt": {"op": "distinct_count", "field": "NonExistentColumn"}},
        }],
        "output": {"rows": {"$ref": "agg#/data"}},
    }
    res = json.loads(asyncio.run(t.execute_camstar_read_plan(bad_field)))
    assert res["complete"] is False

    bad_alias = {
        "version": 1,
        "steps": [{
            "id": "agg",
            "op": "aggregate",
            "dataset": "history",
            "metrics": {"1bad;DROP": {"op": "count"}},
        }],
        "output": {"rows": {"$ref": "agg#/data"}},
    }
    res2 = json.loads(asyncio.run(t.execute_camstar_read_plan(bad_alias)))
    assert res2["complete"] is False


def test_step_execution_history_stages_full_table_and_returns_compact_preview(monkeypatch):
    async def fake_sql(sql):
        if "FROM WorkflowStep ws" in sql:
            return [{
                "WorkflowStepId": "00074e800000004d",
                "WorkflowStepName": "010-CELL-INSP",
                "WorkflowId": "0005aa800000004d",
                "SpecId": "00071c800000004d",
                "WorkflowName": "WF-PACK-01",
                "WorkflowRevision": "A",
            }]
        if "COUNT(DISTINCT h.ContainerId) AS distinct_containers" in sql and "GROUP BY h.TxnTypeName" not in sql:
            return [{
                "total_txns": "101",
                "distinct_containers": "80",
                "earliest_gmt": "2026-10-03T13:21:58.583",
                "latest_gmt": "2026-10-08T03:51:28.167",
            }]
        if "GROUP BY h.TxnTypeName" in sql:
            return [
                {"TxnTypeName": "Start", "txn_count": "80", "distinct_containers": "80"},
                {"TxnTypeName": "MoveStd", "txn_count": "21", "distinct_containers": "21"},
            ]
        if "GROUP BY h.ContainerId" in sql:
            return [
                {
                    "ContainerId": f"cid-{i:04d}",
                    "ContainerName": f"CELL-{i:04d}",
                    "MfgOrderName": "MO-PACK-01",
                    "ProductName": "CELL-A",
                    "ProductRevision": "1",
                    "ContainerStatus": "1" if i % 2 else "2",
                    "CurrentQty": "10",
                    "execution_count": "2" if i < 21 else "1",
                    "txn_type_count": "2" if i < 21 else "1",
                    "first_txn_gmt": "2026-10-03T13:21:58.583",
                    "last_txn_gmt": "2026-10-08T03:51:28.167",
                }
                for i in range(80)
            ]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(c, "sql_rows", fake_sql)

    async def invoke():
        chat_tables.reset_staged()
        result = await templates.step_execution_history({"step_name": "010-CELL-INSP", "preview_limit": 5})
        return result, chat_tables.pop_staged()

    out, staged = asyncio.run(invoke())

    assert out["complete"] is True
    assert out["found"] is True
    assert out["summary"]["distinct_containers"] == 80
    assert out["summary"]["total_txns"] == 101
    assert out["preview_count"] == 5
    assert len(out["preview_rows"]) == 5
    assert out["detail_table_attached"] is True
    assert out["detail_table_stored_rows"] == 80
    assert out["detail_table_complete"] is True
    assert all("页面交互表格卡片" not in w for w in out["warnings"])
    assert staged is not None
    assert len(staged["rows"]) == 80
    assert staged["total_rows"] == 80

    # External MCP HTTP profile must stay host-agnostic and never stage Web tables.
    from core.mcp_directory import http_profile

    async def invoke_external_mcp():
        token = http_profile.set("standard")
        try:
            chat_tables.reset_staged()
            result = await templates.step_execution_history({"step_name": "010-CELL-INSP", "preview_limit": 5})
            return result, chat_tables.pop_staged()
        finally:
            http_profile.reset(token)

    ext_out, ext_staged = asyncio.run(invoke_external_mcp())
    assert ext_out["detail_table_attached"] is False
    assert ext_out["detail_table_stored_rows"] == 0
    assert ext_staged is None
    assert all("页面交互表格卡片" not in w for w in ext_out["warnings"])


def test_table_store_pagination_search_sort_and_csv_export(tmp_path):
    store = chat_tables.TableStore(tmp_path / "tables.sqlite3")
    payload = {
        "title": "010-CELL-INSP · 执行容器明细",
        "subtitle": "去重容器 25 个",
        "note": "完整快照",
        "tool": "run_camstar_read_template",
        "complete": True,
        "total_rows": 25,
        "columns": [
            {"key": "container_name", "label": "容器号"},
            {"key": "execution_count", "label": "执行次数"},
            {"key": "note", "label": "备注"},
        ],
        "rows": [
            {
                "container_name": f"CELL-{i:03d}",
                "execution_count": i + 1,
                "note": "=SUM(A1:A2)" if i == 0 else f"ok-{i}",
            }
            for i in range(25)
        ],
    }
    meta = store.save("CamstarAdmin", "sess-1", "call-1", payload)
    assert meta["total_rows"] == 25
    assert meta["stored_rows"] == 25

    page1 = store.get_page("CamstarAdmin", "sess-1", meta["id"], page=1, page_size=10, sort_by="execution_count", sort_dir="desc")
    assert page1["total_pages"] == 3
    assert len(page1["rows"]) == 10
    assert page1["rows"][0]["execution_count"] == 25

    searched = store.get_page("CamstarAdmin", "sess-1", meta["id"], page=1, page_size=10, q="CELL-000")
    assert searched["filtered_rows"] == 1
    assert searched["rows"][0]["container_name"] == "CELL-000"

    filename, csv_bytes = store.export_csv("CamstarAdmin", "sess-1", meta["id"], q="CELL-000")
    assert filename.endswith(".csv")
    text = csv_bytes.decode("utf-8-sig")
    assert "容器号,执行次数,备注" in text
    assert "'=SUM(A1:A2)" in text  # formula injection neutralized

    listed = store.list("CamstarAdmin", "sess-1", [{"role": "tool", "tool_call_id": "call-1"}])
    assert len(listed) == 1 and listed[0]["id"] == meta["id"]


def test_tool_routing_selects_template_for_step_execution_history_question():
    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    selected = {
        item["function"]["name"]
        for item in select_tools(tools, [{"role": "user", "content": "010-CELL-INSP这个工步经历过多少container的执行"}])
    }
    assert "run_camstar_read_template" in selected
    assert "execute_camstar_read_plan" in selected
