"""Tests for Designer full-table SQL cognition index, metadata fusion,
dynamic FK resolution, ad-hoc large-table safety guard, and context folding.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
from unittest.mock import AsyncMock

import pytest

from agent import context_budget, tool_routing
from core import read_catalog as catalog, ref_resolver, schema_cognition as sc
from tools import queries, read_orchestration as ro


def _build_fixture_index(db_path: Path) -> Path:
    db = sqlite3.connect(db_path)
    db.executescript(
        """
        CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE tables (
            table_name TEXT PRIMARY KEY,
            table_id INTEGER,
            table_type TEXT,
            cdo_name TEXT,
            cdo_id INTEGER,
            parent_cdo TEXT,
            base_table TEXT,
            revision_table TEXT,
            pk_column TEXT,
            name_column TEXT,
            revision_column TEXT,
            display_label TEXT,
            description TEXT,
            workspace TEXT,
            is_large_hint INTEGER DEFAULT 0,
            column_count INTEGER DEFAULT 0,
            live_exists INTEGER DEFAULT -1,
            live_row_estimate INTEGER DEFAULT -1
        );
        CREATE TABLE columns (
            table_name TEXT NOT NULL,
            column_name TEXT NOT NULL,
            column_id INTEGER,
            column_seq INTEGER,
            sql_type TEXT,
            precision_val INTEGER,
            scale_val INTEGER,
            is_pk INTEGER DEFAULT 0,
            pk_seq INTEGER DEFAULT 0,
            usage_id INTEGER DEFAULT 0,
            usage_name TEXT,
            cdo_field_name TEXT,
            field_description TEXT,
            display_label TEXT,
            fk_target_table TEXT,
            fk_target_cdo TEXT,
            fk_target_pk TEXT,
            enum_cdo TEXT,
            is_list INTEGER DEFAULT 0,
            is_indexed INTEGER DEFAULT 0,
            live_exists INTEGER DEFAULT -1,
            PRIMARY KEY (table_name, column_name)
        );
        CREATE TABLE relations (
            from_table TEXT NOT NULL,
            from_column TEXT NOT NULL,
            to_table TEXT NOT NULL,
            to_column TEXT NOT NULL,
            relation_kind TEXT NOT NULL,
            cdo_field_name TEXT,
            label TEXT,
            PRIMARY KEY (from_table, from_column, to_table, to_column)
        );
        CREATE TABLE indexes (
            table_name TEXT NOT NULL,
            index_name TEXT NOT NULL,
            is_unique INTEGER DEFAULT 0,
            columns_json TEXT NOT NULL,
            PRIMARY KEY (table_name, index_name)
        );
        CREATE TABLE enums (
            enum_cdo TEXT NOT NULL,
            member_name TEXT NOT NULL,
            member_value TEXT,
            display_label TEXT,
            PRIMARY KEY (enum_cdo, member_name)
        );
        CREATE TABLE reference_queries (
            query_name TEXT PRIMARY KEY,
            description TEXT,
            db_type TEXT,
            query_text TEXT NOT NULL,
            tables_json TEXT NOT NULL
        );
        """
    )
    db.executemany(
        "INSERT INTO index_meta VALUES (?,?)",
        [
            ("built_at_utc", "2026-12-20T00:00:00+00:00"),
            ("source_mdb", "fixture.mdb"),
        ],
    )
    db.executemany(
        "INSERT INTO tables VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("Container", 1, "InstanceTable", "Container", 1040, "BaseObject", "", "", "ContainerId", "ContainerName", "", "Container", "WIP container", "csi", 0, 5, 1, 5000),
            ("CurrentStatus", 2, "InstanceTable", "CurrentStatus", 1041, "BaseObject", "", "", "CurrentStatusId", "", "", "Current Status", "Container status", "csi", 0, 3, 1, 5000),
            ("MfgOrder", 3, "InstanceTable", "MfgOrder", 1620, "NamedDataObject", "", "", "MfgOrderId", "MfgOrderName", "", "Mfg Order", "Manufacturing order", "csi", 0, 4, 1, 800),
            ("Product", 4, "InstanceTable", "Product", 1580, "RevisionedObject", "ProductBase", "", "ProductId", "", "ProductRevision", "Product", "Product revision", "csi", 0, 4, 1, 200),
            ("ProductBase", 5, "InstanceTable", "ProductBase", 1560, "RevisionBase", "", "Product", "ProductBaseId", "ProductName", "", "Product Base", "Product base", "csi", 0, 3, 1, 120),
            ("HistoryMainline", 6, "InstanceTable", "HistoryMainline", 2440, "BaseObject", "", "", "HistoryMainlineId", "", "", "History Mainline", "Main transaction history", "csi", 1, 4, 1, 2000000),
            ("IssueActualsHistory", 7, "InstanceTable", "IssueActualsHistory", 3001, "ServiceHistoryDetail", "", "", "IssueActualsHistoryId", "", "", "Issue Actuals History", "Component issue actuals", "csi", 1, 4, 1, 300000),
            ("IssueHistoryDetail", 8, "InstanceTable", "IssueHistoryDetail", 3002, "ServiceHistoryDetail", "", "", "IssueHistoryDetailId", "", "", "Issue History Detail", "Issue summary detail", "csi", 1, 3, 1, 250000),
            ("ComponentIssueHistory", 9, "InstanceTable", "ComponentIssueHistory", 3003, "ServiceHistorySummary", "", "", "ComponentIssueHistoryId", "", "", "Component Issue History", "Issue summary", "csi", 1, 2, 1, 200000),
            ("HoldReason", 10, "InstanceTable", "HoldReason", 1930, "UserCode", "", "", "HoldReasonId", "HoldReasonName", "", "Hold Reason", "Container hold reason", "csi", 0, 2, 1, 20),
            ("ResourceDef", 11, "InstanceTable", "Resource", 1200, "NamedDataObject", "", "", "ResourceId", "ResourceName", "", "Resource", "Equipment resource", "csi", 0, 2, 1, 150),
            ("DataCollectionDef", 12, "InstanceTable", "DataCollectionDef", 2100, "RevisionedObject", "DataCollectionDefBase", "", "DataCollectionDefId", "", "DataCollectionDefRevision", "Data Collection Def", "DC def", "csi", 0, 3, 1, 40),
            ("DataCollectionDefBase", 13, "InstanceTable", "DataCollectionDefBase", 2101, "RevisionBase", "", "DataCollectionDef", "DataCollectionDefBaseId", "DataCollectionDefName", "", "Data Collection Def Base", "DC def base", "csi", 0, 3, 1, 25),
        ],
    )
    db.executemany(
        "INSERT INTO columns VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("Container", "ContainerId", 1, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Container Id", "", "", "", "", 0, 1, 1),
            ("Container", "ContainerName", 2, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "Container Name", "", "", "", "", 0, 1, 1),
            ("Container", "MfgOrderId", 3, 3, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "MfgOrder", "", "Mfg Order", "MfgOrder", "MfgOrder", "MfgOrderId", "", 0, 1, 1),
            ("Container", "CurrentStatusId", 4, 4, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "CurrentStatus", "", "Current Status", "CurrentStatus", "CurrentStatus", "CurrentStatusId", "", 0, 1, 1),
            ("Container", "HoldReasonId", 5, 5, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "HoldReason", "", "Hold Reason", "HoldReason", "HoldReason", "HoldReasonId", "", 0, 0, 1),
            ("Container", "ProductId", 6, 6, "SQL_CHAR", 16, 0, 0, 0, 5, "RevisionID", "Product", "", "Product", "Product", "Product", "ProductId", "", 0, 1, 1),
            ("Container", "Status", 7, 7, "SQL_INTEGER", 10, 0, 0, 0, 0, "Default", "Status", "", "Status", "", "", "", "ContainerStatusEnum", 0, 0, 1),
            ("CurrentStatus", "CurrentStatusId", 10, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Current Status Id", "", "", "", "", 0, 1, 1),
            ("CurrentStatus", "InProcess", 11, 2, "SQL_BIT", 1, 0, 0, 0, 0, "Default", "InProcess", "", "In Process", "", "", "", "", 0, 0, 1),
            ("CurrentStatus", "ResourceId", 12, 3, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Resource", "", "Resource", "ResourceDef", "Resource", "ResourceId", "", 0, 0, 1),
            ("MfgOrder", "MfgOrderId", 20, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Mfg Order Id", "", "", "", "", 0, 1, 1),
            ("MfgOrder", "MfgOrderName", 21, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "Mfg Order Name", "", "", "", "", 0, 1, 1),
            ("MfgOrder", "ProductId", 22, 3, "SQL_CHAR", 16, 0, 0, 0, 5, "RevisionID", "Product", "", "Product", "Product", "Product", "ProductId", "", 0, 0, 1),
            ("Product", "ProductId", 30, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Product Id", "", "", "", "", 0, 1, 1),
            ("Product", "ProductBaseId", 31, 2, "SQL_CHAR", 16, 0, 0, 0, 4, "BaseID", "Base", "", "Product Base", "ProductBase", "ProductBase", "ProductBaseId", "", 0, 1, 1),
            ("Product", "ProductRevision", 32, 3, "SQL_VARCHAR", 15, 0, 0, 0, 0, "Default", "Revision", "", "Revision", "", "", "", "", 0, 0, 1),
            ("ProductBase", "ProductBaseId", 40, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Product Base Id", "", "", "", "", 0, 1, 1),
            ("ProductBase", "ProductName", 41, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "Product Name", "", "", "", "", 0, 1, 1),
            ("ProductBase", "RevOfRcdId", 42, 3, "SQL_CHAR", 16, 0, 0, 0, 5, "RevisionID", "RevOfRcd", "", "Rev Of Rcd", "Product", "Product", "ProductId", "", 0, 0, 1),
            ("HistoryMainline", "HistoryMainlineId", 50, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "History Mainline Id", "", "", "", "", 0, 1, 1),
            ("HistoryMainline", "ContainerId", 51, 2, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Container", "", "Container", "Container", "Container", "ContainerId", "", 0, 1, 1),
            ("HistoryMainline", "TxnDateGMT", 52, 3, "SQL_TIMESTAMP", 0, 0, 0, 0, 0, "Default", "TxnDateGMT", "", "Txn Date GMT", "", "", "", "", 0, 1, 1),
            ("HistoryMainline", "ReversalStatus", 53, 4, "SQL_INTEGER", 10, 0, 0, 0, 0, "Default", "ReversalStatus", "", "Reversal Status", "", "", "", "", 0, 0, 1),
            ("IssueActualsHistory", "IssueActualsHistoryId", 60, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Issue Actuals History Id", "", "", "", "", 0, 1, 1),
            ("IssueActualsHistory", "IssueHistoryDetailId", 61, 2, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Parent", "", "Issue History Detail", "IssueHistoryDetail", "IssueHistoryDetail", "IssueHistoryDetailId", "", 0, 1, 1),
            ("IssueActualsHistory", "FromContainerId", 62, 3, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "FromContainer", "", "From Container", "Container", "Container", "ContainerId", "", 0, 0, 1),
            ("IssueActualsHistory", "ResourceId", 63, 4, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Resource", "", "Resource", "ResourceDef", "Resource", "ResourceId", "", 0, 0, 1),
            ("IssueHistoryDetail", "IssueHistoryDetailId", 70, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Issue History Detail Id", "", "", "", "", 0, 1, 1),
            ("IssueHistoryDetail", "ComponentIssueHistoryId", 71, 2, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Parent", "", "Component Issue History", "ComponentIssueHistory", "ComponentIssueHistory", "ComponentIssueHistoryId", "", 0, 1, 1),
            ("ComponentIssueHistory", "ComponentIssueHistoryId", 80, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Component Issue History Id", "", "", "", "", 0, 1, 1),
            ("ComponentIssueHistory", "HistoryMainlineId", 81, 2, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "Parent", "", "History Mainline", "HistoryMainline", "HistoryMainline", "HistoryMainlineId", "", 0, 1, 1),
            ("HoldReason", "HoldReasonId", 90, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Hold Reason Id", "", "", "", "", 0, 1, 1),
            ("HoldReason", "HoldReasonName", 91, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "Hold Reason Name", "", "", "", "", 0, 1, 1),
            ("ResourceDef", "ResourceId", 100, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "Resource Id", "", "", "", "", 0, 1, 1),
            ("ResourceDef", "ResourceName", 101, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "Resource Name", "", "", "", "", 0, 1, 1),
            ("DataCollectionDef", "DataCollectionDefId", 110, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "DC Def Id", "", "", "", "", 0, 1, 1),
            ("DataCollectionDef", "DataCollectionDefBaseId", 111, 2, "SQL_CHAR", 16, 0, 0, 0, 4, "BaseID", "Base", "", "DC Def Base", "DataCollectionDefBase", "DataCollectionDefBase", "DataCollectionDefBaseId", "", 0, 1, 1),
            ("DataCollectionDef", "DataCollectionDefRevision", 112, 3, "SQL_VARCHAR", 15, 0, 0, 0, 0, "Default", "Revision", "", "Revision", "", "", "", "", 0, 0, 1),
            ("DataCollectionDefBase", "DataCollectionDefBaseId", 120, 1, "SQL_CHAR", 16, 0, 1, 1, 1, "InstanceId", "InstanceID", "", "DC Def Base Id", "", "", "", "", 0, 1, 1),
            ("DataCollectionDefBase", "DataCollectionDefName", 121, 2, "SQL_VARCHAR", 30, 0, 0, 0, 0, "Default", "Name", "", "DC Def Name", "", "", "", "", 0, 1, 1),
            ("DataCollectionDefBase", "RevOfRcdId", 122, 3, "SQL_CHAR", 16, 0, 0, 0, 5, "RevisionID", "RevOfRcd", "", "Rev Of Rcd", "DataCollectionDef", "DataCollectionDef", "DataCollectionDefId", "", 0, 0, 1),
            # Column referencing DataCollectionDef so dynamic_fk_by_col picks up DataCollectionDefId
            ("HistoryMainline", "DataCollectionDefId", 54, 5, "SQL_CHAR", 16, 0, 0, 0, 6, "InstanceIdRef", "DataCollectionDef", "", "Data Collection Def", "DataCollectionDef", "DataCollectionDef", "DataCollectionDefId", "", 0, 0, 1),
        ],
    )
    db.executemany(
        "INSERT INTO relations VALUES (?,?,?,?,?,?,?)",
        [
            ("Container", "MfgOrderId", "MfgOrder", "MfgOrderId", "fk", "MfgOrder", "Mfg Order"),
            ("Container", "CurrentStatusId", "CurrentStatus", "CurrentStatusId", "fk", "CurrentStatus", "Current Status"),
            ("Container", "HoldReasonId", "HoldReason", "HoldReasonId", "fk", "HoldReason", "Hold Reason"),
            ("Container", "ProductId", "Product", "ProductId", "fk", "Product", "Product"),
            ("CurrentStatus", "ResourceId", "ResourceDef", "ResourceId", "fk", "Resource", "Resource"),
            ("Product", "ProductBaseId", "ProductBase", "ProductBaseId", "base_rev", "Base", "Product -> ProductBase"),
            ("ProductBase", "RevOfRcdId", "Product", "ProductId", "base_rev", "RevOfRcd", "RevOfRcd"),
            ("HistoryMainline", "ContainerId", "Container", "ContainerId", "fk", "Container", "Container"),
            ("IssueActualsHistory", "IssueHistoryDetailId", "IssueHistoryDetail", "IssueHistoryDetailId", "fk", "Parent", "Issue History Detail"),
            ("IssueActualsHistory", "FromContainerId", "Container", "ContainerId", "fk", "FromContainer", "From Container"),
            ("IssueActualsHistory", "ResourceId", "ResourceDef", "ResourceId", "fk", "Resource", "Resource"),
            ("IssueHistoryDetail", "ComponentIssueHistoryId", "ComponentIssueHistory", "ComponentIssueHistoryId", "fk", "Parent", "Component Issue History"),
            ("ComponentIssueHistory", "HistoryMainlineId", "HistoryMainline", "HistoryMainlineId", "fk", "Parent", "History Mainline"),
        ],
    )
    db.executemany(
        "INSERT INTO indexes VALUES (?,?,?,?)",
        [
            ("Container", "Container1", 1, json.dumps(["ContainerName"])),
            ("HistoryMainline", "HistoryMainline2", 0, json.dumps(["ContainerId", "TxnDateGMT"])),
        ],
    )
    db.executemany(
        "INSERT INTO enums VALUES (?,?,?,?)",
        [
            ("ContainerStatusEnum", "Active", "1", "Active"),
            ("ContainerStatusEnum", "Closed", "2", "Closed"),
        ],
    )
    db.executemany(
        "INSERT INTO reference_queries VALUES (?,?,?,?,?)",
        [
            (
                "GetIssueActualsSample",
                "Select actual issued components and source containers",
                "SQLServer",
                "SELECT TOP 50 c.ContainerName, iah.FromContainerId FROM IssueActualsHistory iah INNER JOIN Container c ON c.ContainerId = iah.FromContainerId",
                json.dumps(["IssueActualsHistory", "Container"]),
            ),
            (
                "AllContainersWithHoldReason",
                "Select containers with hold reason",
                "SQLServer",
                "SELECT c.ContainerName, hr.HoldReasonName FROM Container c LEFT JOIN HoldReason hr ON c.HoldReasonId = hr.HoldReasonId",
                json.dumps(["Container", "HoldReason"]),
            ),
        ],
    )
    db.commit()
    db.close()
    return db_path


@pytest.fixture()
def fixture_index(monkeypatch, tmp_path):
    db_path = _build_fixture_index(tmp_path / "designer_schema_index.sqlite3")
    sc.clear_cache()
    monkeypatch.setattr(sc, "INDEX_DB", db_path)
    yield db_path
    sc.clear_cache()


def test_subgraph_recall_chinese_issue_and_join_paths(fixture_index):
    res = sc.search_schema_subgraph("投料 批次 设备")
    assert res["mode"] == "schema_subgraph"
    assert "IssueActualsHistory" in res["matched_tables"]
    assert "ResourceDef" in res["matched_tables"]
    assert "Container" in res["matched_tables"]
    assert any("IssueActualsHistory" in r["table"] for r in res["semantic_rules"])
    assert any(q["name"] == "GetIssueActualsSample" for q in res["reference_sql_examples"])
    # Direct FK edge between IssueActualsHistory and ResourceDef / Container
    join_sqls = [j.get("sql", "") for j in res["join_paths"]]
    assert any("IssueActualsHistory.ResourceId = ResourceDef.ResourceId" == s for s in join_sqls)


def test_exact_table_and_cdo_lookup_returns_full_detail(fixture_index):
    by_table = sc.search_schema_subgraph("ResourceDef")
    assert by_table["mode"] == "table_detail"
    assert by_table["table"] == "ResourceDef"
    assert by_table["pk_column"] == "ResourceId"
    assert by_table["name_column"] == "ResourceName"

    # Lookup by CDO name "Resource" resolves to physical table ResourceDef
    by_cdo = sc.search_schema_subgraph("Resource")
    assert by_cdo["mode"] == "table_detail"
    assert by_cdo["table"] == "ResourceDef"


def test_versioned_table_auto_includes_base_table(fixture_index):
    res = sc.search_schema_subgraph("产品 工单")
    assert "Product" in res["matched_tables"]
    assert "ProductBase" in res["matched_tables"]
    assert any("ProductBase.ProductName" in r["rule"] for r in res["semantic_rules"])


def test_get_camstar_read_metadata_integrates_schema_without_new_tool(fixture_index):
    overview = json.loads(asyncio.run(ro.get_camstar_read_metadata(kind="overview")))
    assert overview["complete"] is True
    assert overview["metadata"]["schema_cognition"]["available"] is True
    assert overview["metadata"]["schema_cognition"]["table_count"] == 13

    schema_res = json.loads(asyncio.run(ro.get_camstar_read_metadata(kind="schema", name="冻结 容器")))
    assert schema_res["complete"] is True
    assert schema_res["metadata"]["mode"] == "schema_subgraph"
    assert "HoldReason" in schema_res["metadata"]["matched_tables"]
    assert "Container" in schema_res["metadata"]["matched_tables"]
    assert "ContainerStatusEnum" in schema_res["metadata"]["enums"]

    status_only = json.loads(asyncio.run(ro.get_camstar_read_metadata(kind="schema", name="")))
    assert status_only["complete"] is True
    assert status_only["metadata"]["available"] is True


def test_graceful_degradation_when_index_missing(monkeypatch, tmp_path):
    sc.clear_cache()
    monkeypatch.setattr(sc, "INDEX_DB", tmp_path / "missing.sqlite3")
    assert sc.index_status()["available"] is False
    assert sc.resolve_dynamic_fk("HoldReasonId") is None
    with pytest.raises(ValueError, match="认知索引不存在"):
        sc.search_schema_subgraph("投料")
    # Fallback large-table safety guard still works without SQLite index
    assert sc.check_adhoc_sql_safety("SELECT * FROM HistoryMainline") is not None
    assert sc.check_adhoc_sql_safety("SELECT TOP 10 * FROM HistoryMainline") is None
    sc.clear_cache()


def test_ref_resolver_uses_dynamic_fk_for_unmapped_columns_and_preserves_static(fixture_index, monkeypatch):
    ref_resolver.clear_cache()
    sql_seen = []

    async def fake_sql(sql):
        sql_seen.append(sql)
        if "FROM UOM" in sql:
            return [{"UOMId": "0008de8000000002", "UOMName": "PCS"}]
        if "FROM [HoldReason]" in sql:
            return [{"HoldReasonId": "0009000000000001", "HoldReasonName": "QA-HOLD"}]
        if "FROM [DataCollectionDef]" in sql and "LEFT JOIN [DataCollectionDefBase]" in sql:
            return [{
                "DataCollectionDefId": "000a000000000002",
                "DataCollectionDefName": "TempCheck",
                "DataCollectionDefRevision": "2",
            }]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(catalog, "sql_rows", fake_sql)
    rows = [{
        "UOMId": "0008de8000000002",
        "HoldReasonId": "0009000000000001",
        "DataCollectionDefId": "000a000000000002",
    }]
    resolved = asyncio.run(ref_resolver.resolve_for_rows(rows))
    assert resolved["UOMId"]["0008de8000000002"] == "PCS"
    assert resolved["HoldReasonId"]["0009000000000001"] == "QA-HOLD"
    assert resolved["DataCollectionDefId"]["000a000000000002"] == "TempCheck (2)"


def test_execute_adhoc_query_blocks_unbounded_large_table_scan_and_allows_safe_queries(fixture_index, monkeypatch):
    req_mock = AsyncMock(return_value='[{"ok": 1}]')
    monkeypatch.setattr(queries, "request_query", req_mock)

    blocked = asyncio.run(queries.execute_adhoc_query("SELECT * FROM HistoryMainline"))
    assert "安全拦截" in blocked
    req_mock.assert_not_awaited()

    # Safe variants pass through cleanly
    for safe_sql in (
        "SELECT TOP 20 HistoryMainlineId, ContainerId FROM HistoryMainline",
        "SELECT HistoryMainlineId FROM HistoryMainline WHERE ContainerId = '0000000000000001'",
        "SELECT COUNT(*) AS cnt FROM HistoryMainline",
        "SELECT HoldReasonId, HoldReasonName FROM HoldReason",
    ):
        req_mock.reset_mock()
        out = asyncio.run(queries.execute_adhoc_query(safe_sql))
        assert out == '[{"ok": 1}]'
        req_mock.assert_awaited_once()


def test_context_budget_folds_completed_schema_subgraph_responses():
    large_payload = json.dumps(
        {
            "complete": True,
            "metadata": {
                "mode": "schema_subgraph",
                "query": "投料 批次 设备",
                "matched_tables": ["IssueActualsHistory", "Container", "ResourceDef"],
                "tables": [{"table": "IssueActualsHistory", "padding": "x" * 4000}],
            },
        },
        ensure_ascii=False,
    )
    msg = {"role": "tool", "name": "get_camstar_read_metadata", "content": large_payload}
    folded = context_budget._discovery_view(msg, completed=True)
    assert len(folded["content"]) < 500
    parsed = json.loads(folded["content"])
    assert parsed["metadata"]["mode"] == "schema_subgraph"
    assert parsed["metadata"]["matched_tables"] == ["IssueActualsHistory", "Container", "ResourceDef"]


def test_tool_routing_activates_query_group_for_sql_questions():
    mock_tools = [
        {"type": "function", "function": {"name": "get_camstar_read_metadata", "parameters": {}}},
        {"type": "function", "function": {"name": "execute_adhoc_query", "parameters": {}}},
        {"type": "function", "function": {"name": "list_products", "parameters": {}}},
    ]
    for prompt in (
        "帮我写一段查询投料历史和设备关联关系的SQL",
        "Container 和 HistoryMainline 这两张表怎么联表查询？",
    ):
        selected = tool_routing.select_tools(mock_tools, [{"role": "user", "content": prompt}])
        names = {t["function"]["name"] for t in selected}
        assert "get_camstar_read_metadata" in names
        assert "execute_adhoc_query" in names

    # Normal container history question must NOT expose execute_adhoc_query (no route hijacking)
    normal = tool_routing.select_tools(mock_tools, [{"role": "user", "content": "查一下容器 SN-001 的过站历史"}])
    assert "execute_adhoc_query" not in {t["function"]["name"] for t in normal}


def test_built_local_designer_index_smoke_if_present():
    real_db = Path(__file__).resolve().parents[1] / "data" / "designer_schema_index.sqlite3"
    if not real_db.is_file():
        pytest.skip("local designer_schema_index.sqlite3 not built")
    sc.clear_cache()
    status = sc.index_status()
    assert status["available"] is True
    assert status["table_count"] >= 500
    assert status["relation_count"] >= 1000
    assert status["reference_query_count"] >= 100
    sub = sc.search_schema_subgraph("投料 批次 设备")
    assert sub["mode"] == "schema_subgraph"
    assert "IssueActualsHistory" in sub["matched_tables"]
    assert "ResourceDef" in sub["matched_tables"]
    assert len(sub["semantic_rules"]) >= 1
    assert len(sub["reference_sql_examples"]) >= 1

