"""Runtime read-only Designer full-table SQL cognition engine.

Reads the local SQLite metadata index produced by
`scripts/build_designer_schema_index.py` using only Python's standard `sqlite3`.
Provides:
1. Compact business-domain subgraph recall (`search_schema_subgraph`) with
   shortest FK JOIN paths, Base/Revision pairing, relevant enums, L3 semantic
   guardrails, and official Designer SQL reference queries.
2. Full single-table inspection (`inspect_table_schema`).
3. Dynamic FK target & display-label lookup (`resolve_dynamic_fk`,
   `column_display_label`) to extend `core.ref_resolver` without overriding
   hand-reviewed static mappings.
4. Lightweight static safety audit (`check_adhoc_sql_safety`) to guard against
   unbounded full-table scans on known high-volume history/audit tables.

Degrades gracefully when the local SQLite index file is absent.
"""

from __future__ import annotations

from collections import defaultdict, deque
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from config import DESIGNER_SCHEMA_INDEX_DB

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}|[\u4e00-\u9fff]{2,}")

# Default path resolved relative to project root when configured as a relative path.
INDEX_DB: Path = (
    Path(DESIGNER_SCHEMA_INDEX_DB)
    if Path(DESIGNER_SCHEMA_INDEX_DB).is_absolute()
    else _PROJECT_ROOT / DESIGNER_SCHEMA_INDEX_DB
)

# ---------------------------------------------------------------------------
# Bilingual manufacturing domain synonym dictionary -> canonical Camstar tables & keywords
# ---------------------------------------------------------------------------
DOMAIN_SYNONYMS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # keyword_substring -> (boosted_tables, extra_english_terms)
    "工单": (("MfgOrder", "OrderStatus", "MfgOrderMaterialListItem"), ("mfgorder", "order")),
    "订单": (("MfgOrder", "OrderStatus", "SalesOrder"), ("mfgorder", "order")),
    "容器": (("Container", "CurrentStatus", "ContainerLevel"), ("container", "currentstatus")),
    "在制": (("Container", "CurrentStatus", "WorkflowStep", "MfgOrder"), ("container", "currentstatus", "wip")),
    "wip": (("Container", "CurrentStatus", "WorkflowStep", "MfgOrder"), ("container", "currentstatus")),
    "批次": (("Container", "CurrentStatus"), ("container", "batch")),
    "序列号": (("Container", "CurrentStatus"), ("container",)),
    "过站": (("HistoryMainline", "MoveHistory", "MoveInHistory", "WorkflowStep"), ("movehistory", "historymainline")),
    "移站": (("HistoryMainline", "MoveHistory", "WorkflowStep"), ("movehistory", "historymainline")),
    "进站": (("HistoryMainline", "MoveInHistory", "CurrentStatus"), ("moveinhistory", "movein")),
    "历史": (("HistoryMainline",), ("history", "historymainline")),
    "履历": (("HistoryMainline", "MoveHistory"), ("history", "historymainline")),
    "追溯": (("HistoryMainline", "IssueActualsHistory", "Container"), ("history", "genealogy", "issueactuals")),
    "吞吐": (("ThruputHistory", "HistoryMainline", "Container"), ("thruput", "thruputhistory")),
    "报工": (("ThruputHistory", "HistoryMainline", "MfgOrder"), ("thruput", "production")),
    "产量": (("ThruputHistory", "MfgOrder", "Container"), ("thruput", "qty")),
    "投料": (("IssueActualsHistory", "IssueHistoryDetail", "ComponentIssueHistory", "HistoryMainline"), ("issue", "componentissue", "issueactuals")),
    "发料": (("IssueActualsHistory", "IssueHistoryDetail", "ComponentIssueHistory"), ("issue", "componentissue")),
    "用料": (("MfgOrderMaterialListItem", "ProductMaterialListItem", "BOM", "BOMBase"), ("material", "bom")),
    "耗料": (("IssueActualsHistory", "IssueHistoryDetail", "ComponentIssueHistory"), ("issue", "issueactuals")),
    "退料": (("RemovalHistory", "RemovalHistoryDetail", "IssueActualsHistory"), ("removal", "remove")),
    "换料": (("IssueActualsHistory", "RemovalHistoryDetail"), ("replace", "issue", "removal")),
    "报废": (("ChangeQtyHistory", "QtyHistoryDetails", "LossReason", "HistoryMainline"), ("scrap", "loss", "changeqty")),
    "损失": (("ChangeQtyHistory", "QtyHistoryDetails", "LossReason"), ("loss", "changeqty")),
    "扣量": (("ChangeQtyHistory", "QtyHistoryDetails", "LossReason"), ("changeqty", "loss")),
    "不良": (("DefectHistory", "DefectHistoryDetail", "ContainerDefectReason", "HistoryMainline"), ("defect", "reject")),
    "缺陷": (("DefectHistory", "DefectHistoryDetail", "ContainerDefectReason", "ComponentDefectReason"), ("defect",)),
    "返工": (("MoveHistory", "ReworkReason", "CurrentStatus"), ("rework",)),
    "冻结": (("Container", "HoldReason", "HoldReleaseHistory"), ("hold", "holdreason")),
    "挂起": (("Container", "HoldReason", "HoldReleaseHistory"), ("hold", "holdreason")),
    "释放": (("HoldReleaseHistory", "ReleaseReason", "Container"), ("release", "hold")),
    "抽检": (("SamplingPlan", "SamplingPlanBase", "SampleTest", "SampleTestBase", "CollectSamplingDataHistory", "CollectSamplingTestDtlHistory"), ("sampling", "sampletest")),
    "采样": (("SamplingPlan", "SamplingPlanBase", "SamplingLot", "CollectSamplingDataHistory", "CollectSamplingTestDtlHistory"), ("sampling", "sample")),
    "检验": (("CollectSamplingDataHistory", "CollectSamplingTestDtlHistory", "SampleTest", "SampleTestBase"), ("inspection", "sampling")),
    "采集": (("DataPointHistory", "DataPointHistoryDetail", "DataCollectionDef", "DataCollectionDefBase", "DataPoint"), ("datapoint", "datacollection")),
    "参数": (("DataPointHistoryDetail", "DataPointHistory", "DataPoint"), ("datapoint", "parametric")),
    "测量": (("DataPointHistoryDetail", "DataPointHistory", "DataPoint"), ("datapoint", "measurement")),
    "质量事件": (("Event", "EventData", "QualityObject", "Classification", "SubClassification"), ("event", "qualityobject")),
    "事件": (("Event", "EventData", "QualityObject"), ("event",)),
    "ncr": (("NonconformanceReport", "Event", "QualityObject"), ("ncr", "nonconformance")),
    "不合格": (("NonconformanceReport", "Event", "DefectHistory"), ("nonconformance", "defect")),
    "capa": (("CAPA", "Event", "QualityObject"), ("capa",)),
    "审批": (("ApprovalSheet", "ApprovalSheetEntry", "ApprovalDecision", "ApprovalDecisionList"), ("approval", "approvalsheet")),
    "签批": (("ApprovalSheet", "ApprovalSheetEntry", "ApprovalDecision"), ("approval",)),
    "电子签名": (("ESigHistorySummary", "ESigHistoryDetail", "ESigRequirement", "ESigMeaning"), ("esig", "signature")),
    "签名": (("ESigHistorySummary", "ESigHistoryDetail", "ESigRequirement"), ("esig", "signature")),
    "产品": (("Product", "ProductBase", "ProductType"), ("product", "productbase")),
    "物料清单": (("BOM", "BOMBase", "ProductMaterialListItem"), ("bom", "materiallist")),
    "bom": (("BOM", "BOMBase", "ProductMaterialListItem"), ("bom", "materiallist")),
    "工艺路线": (("Workflow", "WorkflowBase", "WorkflowStep", "Path"), ("workflow", "workflowstep")),
    "工艺": (("Workflow", "WorkflowBase", "WorkflowStep", "Spec", "SpecBase", "Operation"), ("workflow", "spec", "operation")),
    "工步": (("WorkflowStep", "Spec", "SpecBase", "Operation"), ("workflowstep", "step")),
    "步骤": (("WorkflowStep", "Path"), ("workflowstep", "step")),
    "规格": (("Spec", "SpecBase", "Operation"), ("spec", "specbase")),
    "工序": (("Operation", "WorkCenter", "Spec", "SpecBase"), ("operation", "workcenter")),
    "工作中心": (("WorkCenter", "Operation", "ResourceDef"), ("workcenter",)),
    "产线": (("MfgLine", "Factory"), ("mfgline",)),
    "工厂": (("Factory", "MfgLine"), ("factory",)),
    "设备": (("ResourceDef", "ResourceStatusCode", "ResourceStatusReason", "ResourceStatusHistory"), ("resource", "resourcedef")),
    "机台": (("ResourceDef", "ResourceStatusCode", "ResourceStatusHistory"), ("resource", "resourcedef")),
    "资源": (("ResourceDef", "ResourceStatusCode", "ResourceGroup"), ("resource", "resourcedef")),
    "载具": (("ResourceDef", "CarrierFamily", "CurrentStatus"), ("carrier", "resource")),
    "保养": (("MaintenanceReq", "MaintenanceReqBase", "MaintenanceStatus", "MaintenanceClass"), ("maintenance", "maintreq")),
    "维修": (("Job", "JobOrder", "ResourceDef"), ("maintenance", "job")),
    "变更包": (("ChangePackage", "TrackableObjectCurrentStatus", "ChangePackageHeader"), ("changepackage",)),
    "eco": (("ChangePackage", "TrackableObjectCurrentStatus"), ("changepackage",)),
    "员工": (("Employee", "RoleDef", "Organization"), ("employee", "role")),
    "人员": (("Employee", "RoleDef"), ("employee",)),
    "角色": (("RoleDef", "Employee"), ("role",)),
    "单位": (("UOM",), ("uom",)),
    "拆分": (("SplitHistory", "SplitHistoryDetails", "Container"), ("split",)),
    "合并": (("CombineHistory", "CombineHistoryDetail", "Container"), ("combine",)),
    "装箱": (("Container", "HistoryMainline"), ("associate", "parentcontainer")),
    "贴片": (("ES_BOM", "ES_ProductionBOM", "A_FeederSlot", "IssueActualsHistory"), ("es_", "feeder")),
    "电子": (("ES_BOM", "ES_ProductionBOM", "ES_JSONPanel", "ES_NPIJob"), ("es_",)),
    "拼板": (("ES_JSONPanel", "Container"), ("panel", "es_jsonpanel")),
    "spc": (("SPCChartDef", "DataPointHistoryDetail", "DataPointHistory"), ("spc", "datapoint")),
}

# ---------------------------------------------------------------------------
# L3 Table-level business semantic rules (always attached when tables are recalled)
# ---------------------------------------------------------------------------
TABLE_SEMANTIC_RULES: dict[str, list[str]] = {
    "Container": [
        "Container.Status 枚举：1=活动(Active)、2=已关闭(Closed)、3=在途(InTransit)、4=已发料组件(IssuedComponent)、5=已删除(Deleted)。",
        "统计工单实际首箱开工（FactoryStartDateGMT）或历史覆盖时，不能默认排除已关闭容器 Status=2。",
        "存在父子层级（ParentContainerId / ChildCount）时，直接 SUM(Qty) 会重复累加父子数量；统计在制不能只看 InProcess=1，应结合 Status=1 AND ProductionComplete=0。",
    ],
    "CurrentStatus": [
        "Container 通过 Container.CurrentStatusId = CurrentStatus.CurrentStatusId 关联当前工步（WorkflowStepId）、规格（SpecId）、设备/载具（ResourceId/CarrierId）及加工中标记（InProcess）。",
        "InProcess=1 仅表示已进站加工中，未进站排队容器（InProcess=0）同样属于在制容器。",
    ],
    "MfgOrder": [
        "MfgOrder.PlannedStartDateGMT 为计划开工；ProductionStartDateGMT / ProductionCompleteDateGMT 为工单原生生产起止，不能与容器最早 FactoryStartDateGMT 混为一谈。",
        "无当前关联容器不等于历史从未开工（可能存在改绑或拆合）。",
    ],
    "HistoryMainline": [
        "HistoryMainline 为千万级核心历史主表，查询务必带时间窗（TxnDateGMT）或容器/工步过滤及 TOP 限制。",
        "统计有效生产/过站/投料/采集历史时，默认应加 ReversalStatus = 1 排除已冲销记录（除非明确审计冲销流水）。",
        "时间字段以 *GMT 为 UTC 基准，本地无偏移时间字段不臆测 MES 服务器时区。",
    ],
    "Product": [
        "Product 为版本化表，产品名称在 ProductBase.ProductName，版本号在 Product.ProductRevision，通过 Product.ProductBaseId = ProductBase.ProductBaseId 关联；当前生效版本（ROR）由 ProductBase.RevOfRcdId = Product.ProductId 标识。",
    ],
    "Workflow": [
        "Workflow 为版本化表，路线名称在 WorkflowBase.WorkflowName，版本号在 Workflow.WorkflowRevision，通过 Workflow.WorkflowBaseId = WorkflowBase.WorkflowBaseId 关联。",
    ],
    "Spec": [
        "Spec 为版本化表，规格名称在 SpecBase.SpecName，版本号在 Spec.SpecRevision，通过 Spec.SpecBaseId = SpecBase.SpecBaseId 关联。",
    ],
    "BOM": [
        "BOM 为版本化表，名称在 BOMBase.BOMName，版本号在 BOM.BOMRevision，通过 BOM.BOMBaseId = BOMBase.BOMBaseId 关联。",
    ],
    "DataCollectionDef": [
        "DataCollectionDef 为版本化表，名称在 DataCollectionDefBase.DataCollectionDefName，版本号在 DataCollectionDef.DataCollectionDefRevision。",
    ],
    "IssueActualsHistory": [
        "投料实际历史链路：IssueActualsHistory.IssueHistoryDetailId -> IssueHistoryDetail.ComponentIssueHistoryId -> ComponentIssueHistory.HistoryMainlineId -> HistoryMainline（建议关联 HistoryMainline 并筛选 ReversalStatus = 1）。",
    ],
    "DataPointHistoryDetail": [
        "普通采集明细链路：DataPointHistoryDetail.DataPointHistoryId -> DataPointHistory.HistoryMainlineId -> HistoryMainline（注意大表过滤与 ReversalStatus = 1）。",
    ],
    "DefectHistory": [
        "不良/缺陷历史通过 DefectHistory.HistoryMainlineId -> HistoryMainline 关联容器与事务时间，注意区分缺陷次数与不良件数，避免重复统计已冲销记录。",
    ],
    "ChangeQtyHistory": [
        "数量损失/报废历史通过 ChangeQtyHistory.HistoryMainlineId -> HistoryMainline，明细在 QtyHistoryDetails。",
    ],
    "ResourceDef": [
        "设备/机台/载具物理主表名为 ResourceDef（而非 Resource），主键 ResourceId、名称 ResourceName。",
    ],
    "ChangePackage": [
        "ChangePackage 的当前流程步骤通过 ChangePackage.CurrentStatusId = TrackableObjectCurrentStatus.TrackableObjectCurrentStatusId 关联。",
    ],
    "CollectSamplingDataHistory": [
        "抽检采集历史中带原因组的 Rejects 为运行累计，不能直接把各明细行 Rejects 相加当作本次不良；逐原因明细增量在 CollectSamplingTestDtlHistory。",
    ],
    "Event": [
        "Event.OccurrenceDate / ReportedDate 与 EventData.DateReceived / ReportDate 是不同字段组；Event 通过 Event.EventDataId = EventData.EventDataId 关联扩展资料。",
    ],
    "ApprovalSheet": [
        "审批表（ApprovalSheet）下挂多条审批条目（ApprovalSheetEntry），决策码定义在 ApprovalDecision / ApprovalDecisionList；注意区分路由状态码与决策码。",
    ],
}

# Built-in fallback high-volume tables when index is unavailable
_FALLBACK_LARGE_TABLES = frozenset({
    "HistoryMainline",
    "HistoryDetails",
    "MoveHistory",
    "MoveInHistory",
    "ThruputHistory",
    "IssueActualsHistory",
    "IssueHistoryDetail",
    "DataPointHistory",
    "DataPointHistoryDetail",
    "AuditTrailHeader",
    "AuditTrailField",
    "ResourceStatusHistory",
    "CollectSamplingDataHistory",
    "CollectSamplingTestDtlHistory",
    "DefectHistory",
    "DefectHistoryDetail",
    "ChangeQtyHistory",
    "QtyHistoryDetails",
    "ReversalInfo",
})

# ---------------------------------------------------------------------------
# In-memory read-only snapshot cache keyed by (resolved_path, mtime_ns, size)
# ---------------------------------------------------------------------------
_cache_key: tuple[str, int, int] | None = None
_cache_data: dict[str, Any] | None = None


def clear_cache() -> None:
    global _cache_key, _cache_data
    _cache_key = None
    _cache_data = None


def _index_path() -> Path:
    return INDEX_DB


def _load_snapshot() -> dict[str, Any] | None:
    global _cache_key, _cache_data
    path = _index_path()
    if not path.is_file():
        return None
    stat = path.stat()
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    if _cache_key == key and _cache_data is not None:
        return _cache_data

    db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        meta = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM index_meta")}
        tables: dict[str, dict[str, Any]] = {}
        tables_ci: dict[str, str] = {}
        cdo_to_tables: dict[str, list[str]] = defaultdict(list)
        large_tables: set[str] = set()

        for r in db.execute("SELECT * FROM tables"):
            item = dict(r)
            tname = item["table_name"]
            tables[tname] = item
            tables_ci[tname.casefold()] = tname
            if item.get("cdo_name"):
                cdo_to_tables[item["cdo_name"].casefold()].append(tname)
            if item.get("is_large_hint"):
                large_tables.add(tname.casefold())

        cols_by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
        col_fk_candidates: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        col_labels: dict[str, str] = {}
        for r in db.execute("SELECT * FROM columns ORDER BY table_name, column_seq, column_name"):
            c = dict(r)
            tname = c["table_name"]
            cname = c["column_name"]
            cols_by_table[tname].append(c)
            if c.get("display_label") and cname not in col_labels:
                col_labels[cname] = c["display_label"]
            if c.get("fk_target_table") and c.get("fk_target_pk"):
                col_fk_candidates[cname.casefold()].append(
                    (c["fk_target_table"], c["fk_target_pk"], tname)
                )

        rels_from: dict[str, list[dict[str, Any]]] = defaultdict(list)
        rels_to: dict[str, list[dict[str, Any]]] = defaultdict(list)
        adj: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for r in db.execute("SELECT * FROM relations"):
            rel = dict(r)
            ft, tt = rel["from_table"], rel["to_table"]
            rels_from[ft].append(rel)
            rels_to[tt].append(rel)
            if ft != tt:
                adj[ft].append((tt, rel))
                adj[tt].append((ft, rel))

        indexes_by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in db.execute("SELECT * FROM indexes"):
            indexes_by_table[r["table_name"]].append(
                {
                    "index_name": r["index_name"],
                    "is_unique": bool(r["is_unique"]),
                    "columns": json.loads(r["columns_json"]),
                }
            )

        enums: dict[str, list[dict[str, str]]] = defaultdict(list)
        for r in db.execute("SELECT * FROM enums"):
            enums[r["enum_cdo"]].append(
                {
                    "member": r["member_name"],
                    "value": r["member_value"],
                    "label": r["display_label"],
                }
            )

        ref_queries: list[dict[str, Any]] = []
        for r in db.execute("SELECT * FROM reference_queries"):
            ref_queries.append(
                {
                    "query_name": r["query_name"],
                    "description": r["description"],
                    "db_type": r["db_type"],
                    "query_text": r["query_text"],
                    "tables": json.loads(r["tables_json"]),
                }
            )

        # Precompute unique dynamic FK resolution targets by column name
        dynamic_fk_by_col: dict[str, dict[str, str]] = {}
        for cname_cf, targets in col_fk_candidates.items():
            # Count distinct (target_table, target_pk) votes
            votes: dict[tuple[str, str], int] = defaultdict(int)
            for tt, tpk, _ in targets:
                if tt in tables and _SAFE_IDENT_RE.fullmatch(tt) and _SAFE_IDENT_RE.fullmatch(tpk):
                    votes[(tt, tpk)] += 1
            if not votes:
                continue
            ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0][0]))
            # Accept when unambiguous (single target or overwhelming majority >= 80%)
            total = sum(votes.values())
            (best_tt, best_pk), best_cnt = ranked[0]
            if len(ranked) > 1 and best_cnt / total < 0.8:
                continue
            tinfo = tables[best_tt]
            spec: dict[str, str] = {
                "target_table": best_tt,
                "pk_column": best_pk,
                "name_column": tinfo.get("name_column") or "",
                "base_table": tinfo.get("base_table") or "",
                "revision_column": tinfo.get("revision_column") or "",
                "base_pk_column": "",
                "base_name_column": "",
            }
            if spec["base_table"] and spec["base_table"] in tables:
                binfo = tables[spec["base_table"]]
                spec["base_pk_column"] = binfo.get("pk_column") or ""
                spec["base_name_column"] = binfo.get("name_column") or ""
            # Only register if we actually know a safe human-readable name column
            has_direct_name = bool(spec["name_column"] and _SAFE_IDENT_RE.fullmatch(spec["name_column"]))
            has_base_name = bool(
                spec["base_table"]
                and spec["base_pk_column"]
                and spec["base_name_column"]
                and _SAFE_IDENT_RE.fullmatch(spec["base_table"])
                and _SAFE_IDENT_RE.fullmatch(spec["base_pk_column"])
                and _SAFE_IDENT_RE.fullmatch(spec["base_name_column"])
            )
            if has_direct_name or has_base_name:
                dynamic_fk_by_col[cname_cf] = spec

        snapshot = {
            "path": str(path.resolve()),
            "meta": meta,
            "tables": tables,
            "tables_ci": tables_ci,
            "cdo_to_tables": dict(cdo_to_tables),
            "cols_by_table": dict(cols_by_table),
            "rels_from": dict(rels_from),
            "rels_to": dict(rels_to),
            "adj": dict(adj),
            "indexes_by_table": dict(indexes_by_table),
            "enums": dict(enums),
            "ref_queries": ref_queries,
            "large_tables": large_tables,
            "dynamic_fk_by_col": dynamic_fk_by_col,
            "col_labels": col_labels,
        }
        _cache_key = key
        _cache_data = snapshot
        return snapshot
    finally:
        db.close()


def index_status() -> dict[str, Any]:
    """Compact summary for `get_camstar_read_metadata(kind='overview')`."""
    snap = _load_snapshot()
    if snap is None:
        return {
            "available": False,
            "note": "本地 Designer 全表认知索引尚未构建；可运行 scripts/build_designer_schema_index.py 生成。",
        }
    meta = snap["meta"]
    cal = None
    if "live_calibration" in meta:
        try:
            cal = json.loads(meta["live_calibration"])
        except ValueError:
            cal = None
    return {
        "available": True,
        "table_count": len(snap["tables"]),
        "relation_count": sum(len(v) for v in snap["rels_from"].values()),
        "reference_query_count": len(snap["ref_queries"]),
        "built_at_utc": meta.get("built_at_utc", ""),
        "live_calibrated": bool(cal),
        "usage": '长尾跨表查询或生成 SQL 时调用 get_camstar_read_metadata(kind="schema", name="业务关键词或精确表名")。',
    }


def _collect_semantic_rules(table_names: list[str], query_text: str = "") -> list[dict[str, str]]:
    rules: list[dict[str, str]] = []
    seen: set[str] = set()
    for tname in table_names:
        for rule in TABLE_SEMANTIC_RULES.get(tname, ()):
            if rule not in seen:
                seen.add(rule)
                rules.append({"table": tname, "rule": rule, "source": "built_in_cognition"})

    # Best-effort inclusion of active reviewed rules from agent.learning matching these tables/query
    try:
        from agent.learning import recall_knowledge

        probe = " ".join([query_text, *table_names]).strip()
        if probe:
            for item in recall_knowledge(probe, limit=3):
                content = str(item.get("content") or "").strip()
                if content and content not in seen:
                    seen.add(content)
                    rules.append(
                        {
                            "table": item.get("topic") or "learned",
                            "rule": content,
                            "source": "reviewed_learning",
                        }
                    )
    except Exception:
        pass
    return rules[:12]


def _pick_reference_queries(
    snap: dict[str, Any],
    table_names: list[str],
    terms: set[str],
    limit: int = 2,
) -> list[dict[str, Any]]:
    tset = {t.casefold() for t in table_names}
    scored: list[tuple[int, dict[str, Any]]] = []
    for q in snap["ref_queries"]:
        qtables = [t for t in q["tables"] if t]
        overlap = sum(1 for t in qtables if t.casefold() in tset)
        if overlap == 0:
            continue
        blob = (q["query_name"] + " " + q["description"]).casefold()
        term_hits = sum(1 for term in terms if term in blob)
        score = overlap * 10 + term_hits * 4 - max(0, len(qtables) - 6)
        if score > 0:
            scored.append((score, q))
    scored.sort(key=lambda x: (-x[0], len(x[1]["query_text"]), x[1]["query_name"]))
    out = []
    for _, q in scored[:limit]:
        sql = q["query_text"].strip()
        if len(sql) > 900:
            sql = sql[:900].rstrip() + "\n-- [truncated]"
        out.append(
            {
                "name": q["query_name"],
                "description": q["description"],
                "tables": q["tables"],
                "sql": sql,
            }
        )
    return out


def _select_key_columns(cols: list[dict[str, Any]], terms: set[str], max_cols: int = 24) -> list[dict[str, Any]]:
    """Select the most informative columns for subgraph output without dumping 150+ columns."""
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, c in enumerate(cols):
        if c.get("live_exists") == 0:
            continue
        cname = c["column_name"]
        clower = cname.casefold()
        score = 0
        if c.get("is_pk"):
            score += 100
        if c.get("fk_target_table"):
            score += 45
        if clower.endswith(("name", "revision", "status", "qty", "qty2", "date", "dategmt", "reasonid")):
            score += 40
        if c.get("is_indexed"):
            score += 25
        if c.get("enum_cdo"):
            score += 20
        if clower in ("description", "comments", "isfrozen", "inprocess", "inrework", "productioncomplete", "reversalstatus", "sequence", "islaststep", "steptype", "txntypename", "txnservicename", "datavalue", "datapointname"):
            score += 35
        blob = (cname + " " + (c.get("display_label") or "") + " " + (c.get("cdo_field_name") or "")).casefold()
        if any(t in blob for t in terms):
            score += 60
        scored.append((score, idx, c))
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = [c for _, _, c in scored[:max_cols]]
    chosen.sort(key=lambda c: (0 if c.get("is_pk") else 1, c.get("column_seq") or 0, c["column_name"]))
    out = []
    for c in chosen:
        entry: dict[str, Any] = {
            "name": c["column_name"],
            "type": c["sql_type"],
        }
        if c.get("is_pk"):
            entry["pk"] = True
        if c.get("is_indexed") and not c.get("is_pk"):
            entry["indexed"] = True
        if c.get("display_label") and c["display_label"].casefold() != c["column_name"].casefold():
            entry["label"] = c["display_label"]
        if c.get("fk_target_table"):
            entry["fk"] = f"{c['fk_target_table']}.{c['fk_target_pk']}"
        if c.get("enum_cdo"):
            entry["enum"] = c["enum_cdo"]
        out.append(entry)
    return out


def _find_join_paths(snap: dict[str, Any], table_names: list[str], max_hops: int = 2) -> list[dict[str, Any]]:
    """Find direct and 1-bridge-table shortest FK join paths among recalled tables."""
    adj = snap["adj"]
    tset = set(table_names)
    direct: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()

    # 1. Direct edges between any two tables in the recalled set
    for t in table_names:
        for rel in snap["rels_from"].get(t, ()):
            tt = rel["to_table"]
            if tt in tset and tt != t:
                key = (rel["from_table"], rel["from_column"], tt, rel["to_column"])
                if key not in seen_edges:
                    seen_edges.add(key)
                    direct.append(
                        {
                            "from": f"{rel['from_table']}.{rel['from_column']}",
                            "to": f"{tt}.{rel['to_column']}",
                            "kind": rel["relation_kind"],
                            "sql": f"{rel['from_table']}.{rel['from_column']} = {tt}.{rel['to_column']}",
                        }
                    )

    # 2. For pairs not directly connected, find 2-hop bridge paths (up to 6 extra bridges)
    connected = {(e["from"].split(".")[0], e["to"].split(".")[0]) for e in direct}
    connected |= {(b, a) for a, b in connected}
    bridges: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for i, src in enumerate(table_names):
        for dst in table_names[i + 1 :]:
            if (src, dst) in connected or (src, dst) in seen_pairs:
                continue
            seen_pairs.add((src, dst))
            # BFS up to max_hops
            queue: deque[tuple[str, list[dict[str, Any]]]] = deque([(src, [])])
            visited = {src}
            found_path: list[dict[str, Any]] | None = None
            while queue:
                cur, path = queue.popleft()
                if len(path) >= max_hops:
                    continue
                for nxt, rel in adj.get(cur, ()):
                    if nxt in visited:
                        continue
                    # Skip noisy RI/System tables as bridges
                    nt_type = snap["tables"].get(nxt, {}).get("table_type", "")
                    if nt_type in ("RITable", "SystemTable") and nxt != dst:
                        continue
                    new_path = path + [rel]
                    if nxt == dst:
                        found_path = new_path
                        break
                    visited.add(nxt)
                    queue.append((nxt, new_path))
                if found_path:
                    break
            if found_path and len(found_path) == 2:
                bridges.append(
                    {
                        "pair": f"{src} <-> {dst}",
                        "hops": [
                            f"{r['from_table']}.{r['from_column']} = {r['to_table']}.{r['to_column']}"
                            for r in found_path
                        ],
                    }
                )
                if len(bridges) >= 6:
                    break
        if len(bridges) >= 6:
            break

    return direct[:20] + bridges


def _collect_enums_for_tables(snap: dict[str, Any], table_names: list[str], limit: int = 4) -> dict[str, list[dict[str, str]]]:
    found: dict[str, list[dict[str, str]]] = {}
    for t in table_names:
        for c in snap["cols_by_table"].get(t, ()):
            ec = c.get("enum_cdo")
            if ec and ec not in found and ec in snap["enums"]:
                found[ec] = snap["enums"][ec][:15]
                if len(found) >= limit:
                    return found
    return found


def inspect_table_schema(table_name: str) -> dict[str, Any]:
    """Return full Designer metadata, FKs, indexes, semantics and SQL examples for one table."""
    snap = _load_snapshot()
    if snap is None:
        raise ValueError("本地 Designer 全表认知索引不存在；请先运行 scripts/build_designer_schema_index.py 构建。")

    key = table_name.strip().casefold()
    resolved = snap["tables_ci"].get(key)
    if not resolved and key in snap["cdo_to_tables"]:
        resolved = snap["cdo_to_tables"][key][0]
    if not resolved:
        raise ValueError(f"未在 Designer 认知索引中找到表或 CDO：{table_name}")

    tinfo = snap["tables"][resolved]
    cols = snap["cols_by_table"].get(resolved, [])
    compact_cols = []
    for c in cols:
        entry: dict[str, Any] = {
            "name": c["column_name"],
            "type": c["sql_type"],
        }
        if c.get("is_pk"):
            entry["pk"] = True
        if c.get("is_indexed") and not c.get("is_pk"):
            entry["indexed"] = True
        if c.get("display_label") and c["display_label"].casefold() != c["column_name"].casefold():
            entry["label"] = c["display_label"]
        if c.get("fk_target_table"):
            entry["fk"] = f"{c['fk_target_table']}.{c['fk_target_pk']}"
        if c.get("enum_cdo"):
            entry["enum"] = c["enum_cdo"]
        if c.get("live_exists") == 0:
            entry["live_exists"] = False
        compact_cols.append(entry)

    related_tables = [resolved]
    if tinfo.get("base_table"):
        related_tables.append(tinfo["base_table"])
    if tinfo.get("revision_table"):
        related_tables.append(tinfo["revision_table"])

    outgoing = [
        {
            "column": r["from_column"],
            "to": f"{r['to_table']}.{r['to_column']}",
            "kind": r["relation_kind"],
            "field": r["cdo_field_name"],
        }
        for r in snap["rels_from"].get(resolved, ())
    ]
    incoming = [
        {
            "from": f"{r['from_table']}.{r['from_column']}",
            "to_column": r["to_column"],
            "kind": r["relation_kind"],
        }
        for r in snap["rels_to"].get(resolved, ())[:20]
    ]

    result: dict[str, Any] = {
        "mode": "table_detail",
        "table": resolved,
        "table_type": tinfo["table_type"],
        "cdo_name": tinfo["cdo_name"],
        "parent_cdo": tinfo["parent_cdo"],
        "display_label": tinfo["display_label"],
        "description": tinfo["description"],
        "pk_column": tinfo["pk_column"],
        "name_column": tinfo["name_column"],
        "revision_column": tinfo["revision_column"],
        "base_table": tinfo["base_table"],
        "revision_table": tinfo["revision_table"],
        "is_large_hint": bool(tinfo["is_large_hint"]),
        "column_count": len(compact_cols),
        "columns": compact_cols,
        "indexes": snap["indexes_by_table"].get(resolved, []),
        "outgoing_fks": outgoing,
        "incoming_refs_sample": incoming,
        "enums": _collect_enums_for_tables(snap, [resolved]),
        "semantic_rules": _collect_semantic_rules(related_tables, resolved),
        "reference_sql_examples": _pick_reference_queries(snap, related_tables, {resolved.casefold()}, limit=2),
        "source": "local Designer full-table SQL cognition index",
    }
    if tinfo.get("live_exists", -1) >= 0:
        result["live_exists"] = bool(tinfo["live_exists"])
    if tinfo.get("live_row_estimate", -1) >= 0:
        result["live_row_estimate"] = tinfo["live_row_estimate"]
    return result


def search_schema_subgraph(query: str, max_tables: int = 6) -> dict[str, Any]:
    """Recall a compact, high-precision Designer table subgraph for natural-language queries."""
    snap = _load_snapshot()
    if snap is None:
        raise ValueError("本地 Designer 全表认知索引不存在；请先运行 scripts/build_designer_schema_index.py 构建。")

    raw_q = (query or "").strip()
    if not raw_q:
        raise ValueError("请提供业务关键词或表名（例如 '投料 批次 设备' 或 'IssueActualsHistory'）。")

    # Exact table or CDO match shortcut when caller passes a single identifier
    if _SAFE_IDENT_RE.fullmatch(raw_q):
        cf = raw_q.casefold()
        if cf in snap["tables_ci"] or cf in snap["cdo_to_tables"]:
            return inspect_table_schema(raw_q)

    q_lower = raw_q.casefold()
    terms: set[str] = {t.casefold() for t in _TOKEN_RE.findall(raw_q)}
    boosted_tables: dict[str, int] = defaultdict(int)

    for zh_key, (tbls, en_terms) in DOMAIN_SYNONYMS.items():
        if zh_key in q_lower:
            for idx, t in enumerate(tbls):
                boosted_tables[t.casefold()] += max(45, 90 - idx * 12)
            for et in en_terms:
                terms.add(et.casefold())

    # Also handle explicit table/CDO mentions inside a longer sentence
    for tok in list(terms):
        if tok in snap["tables_ci"]:
            boosted_tables[tok] += 130
        if tok in snap["cdo_to_tables"]:
            for t in snap["cdo_to_tables"][tok]:
                boosted_tables[t.casefold()] += 110

    wants_ri_or_sys = any(k in q_lower for k in ("冲销", "reversal", "systemtable", "审计", "audit"))
    scored: list[tuple[int, str]] = []
    for tname, tinfo in snap["tables"].items():
        t_cf = tname.casefold()
        score = boosted_tables.get(t_cf, 0)
        cdo_cf = (tinfo.get("cdo_name") or "").casefold()
        lbl_cf = (tinfo.get("display_label") or "").casefold()
        desc_cf = (tinfo.get("description") or "").casefold()

        for term in terms:
            if len(term) < 2:
                continue
            if term == t_cf or term == cdo_cf:
                score += 120
            elif term in t_cf:
                score += 36
            elif term in cdo_cf:
                score += 28
            if term in lbl_cf:
                score += 20
            if term in desc_cf:
                score += 8

        # Match column names (capped contribution to avoid huge generic tables winning solely on 1 column)
        col_hits = 0
        for c in snap["cols_by_table"].get(tname, ()):
            c_cf = c["column_name"].casefold()
            if any(term in c_cf for term in terms if len(term) >= 3):
                col_hits += 1
        score += min(col_hits, 4) * 10

        if score <= 0:
            continue

        # Structural priors
        ttype = tinfo.get("table_type") or ""
        if ttype == "InstanceTable":
            score += 12
        elif ttype == "ListTable":
            score -= 6
        elif ttype in ("RITable", "SystemTable") and not wants_ri_or_sys:
            score -= 40

        if tinfo.get("live_exists") == 0:
            score -= 50
        elif tinfo.get("live_row_estimate", -1) > 0:
            score += 8

        if score > 0:
            scored.append((score, tname))

    scored.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    chosen_names = [t for _, t in scored[: max(1, min(max_tables, 8))]]

    # Auto-include paired Base table for any recalled Revision table (up to +2 tables)
    extras: list[str] = []
    for t in chosen_names:
        bt = snap["tables"][t].get("base_table")
        if bt and bt not in chosen_names and bt not in extras and len(extras) < 2:
            extras.append(bt)
    chosen_names.extend(extras)

    tables_payload = []
    for t in chosen_names:
        tinfo = snap["tables"][t]
        cols = snap["cols_by_table"].get(t, ())
        entry: dict[str, Any] = {
            "table": t,
            "cdo_name": tinfo["cdo_name"],
            "table_type": tinfo["table_type"],
            "display_label": tinfo["display_label"],
            "pk_column": tinfo["pk_column"],
            "name_column": tinfo["name_column"],
            "revision_column": tinfo["revision_column"],
            "base_table": tinfo["base_table"],
            "revision_table": tinfo["revision_table"],
            "is_large_hint": bool(tinfo["is_large_hint"]),
            "total_columns": len(cols),
            "key_columns": _select_key_columns(list(cols), terms, max_cols=20),
        }
        if tinfo.get("live_row_estimate", -1) >= 0:
            entry["live_row_estimate"] = tinfo["live_row_estimate"]
        tables_payload.append(entry)

    return {
        "mode": "schema_subgraph",
        "query": raw_q,
        "matched_tables": chosen_names,
        "tables": tables_payload,
        "join_paths": _find_join_paths(snap, chosen_names),
        "enums": _collect_enums_for_tables(snap, chosen_names),
        "semantic_rules": _collect_semantic_rules(chosen_names, raw_q),
        "reference_sql_examples": _pick_reference_queries(snap, chosen_names, terms, limit=2),
        "sql_generation_tips": [
            "生成或执行 SQL 时，对大表（is_large_hint=true）务必使用 TOP 限制及时间/主键/外键筛选。",
            "版本化表（含 base_table）须关联 Base 表获取名称，且按 RevOfRcdId 判断当前生效版本。",
            "需要查看某张表的全部字段与索引时，再调用 get_camstar_read_metadata(kind='schema', name='精确表名')。",
        ],
        "source": "local Designer full-table SQL cognition index",
    }


def resolve_dynamic_fk(column_name: str) -> dict[str, str] | None:
    """Return validated Designer FK target spec for a column not in static FIELD_TO_KIND."""
    snap = _load_snapshot()
    if snap is None or not column_name:
        return None
    return snap["dynamic_fk_by_col"].get(column_name.strip().casefold())


def column_display_label(column_name: str) -> str | None:
    """Return Designer DisplayNameLabel for a physical column if available."""
    snap = _load_snapshot()
    if snap is None or not column_name:
        return None
    return snap["col_labels"].get(column_name)


# ---------------------------------------------------------------------------
# L4 Lightweight static safety guard for execute_adhoc_query
# ---------------------------------------------------------------------------
_SQL_FROM_JOIN_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+(?:\[?[A-Za-z_][A-Za-z0-9_]*\]?\.)?\[?([A-Za-z_][A-Za-z0-9_]*)\]?",
    re.IGNORECASE,
)
_SQL_BOUNDED_RE = re.compile(r"\b(?:TOP\s*\(?\s*\d+|FETCH\s+NEXT\s+\d+)\b", re.IGNORECASE)
_SQL_WHERE_RE = re.compile(r"\bWHERE\b", re.IGNORECASE)
_SQL_AGGREGATE_RE = re.compile(r"\b(?:COUNT|SUM|MIN|MAX|AVG)\s*\(|\bGROUP\s+BY\b", re.IGNORECASE)


def check_adhoc_sql_safety(query_text: str) -> str | None:
    """Reject obvious unbounded full-table scans on known high-volume tables.

    Returns an error message string if blocked, or None when safe to execute.
    Legitimate queries with TOP/FETCH, WHERE filtering, or SQL aggregation pass through.
    """
    if not query_text:
        return None
    snap = _load_snapshot()
    large_set = snap["large_tables"] if snap is not None else {t.casefold() for t in _FALLBACK_LARGE_TABLES}

    referenced_large: list[str] = []
    seen: set[str] = set()
    for m in _SQL_FROM_JOIN_RE.finditer(query_text):
        t = m.group(1)
        cf = t.casefold()
        if cf in large_set and cf not in seen:
            seen.add(cf)
            referenced_large.append(t)

    if not referenced_large:
        return None

    has_bound = bool(_SQL_BOUNDED_RE.search(query_text))
    has_where = bool(_SQL_WHERE_RE.search(query_text))
    has_agg = bool(_SQL_AGGREGATE_RE.search(query_text))

    if not has_bound and not has_where and not has_agg:
        tables_str = ", ".join(referenced_large)
        return (
            f"❌ 安全拦截：检测到对高容量历史/审计表（{tables_str}）的无界全表扫描"
            "（缺少 TOP/FETCH 限制、WHERE 过滤条件与聚合）。"
            "请补充 TOP N（例如 SELECT TOP 100）及必要的 WHERE 筛选条件（如时间窗或容器/工单 ID）后再执行。"
        )
    return None
