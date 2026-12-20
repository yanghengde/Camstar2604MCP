"""Build the local Designer full-table SQL cognition index (SQLite).

Reads a read-only Opcenter/Camstar Designer MDB (e.g. InSite.mdb) using pyodbc
and produces a compact, self-contained SQLite index (`data/designer_schema_index.sqlite3`)
that CamstarModelingMCP reads at runtime using only Python's standard `sqlite3`.

Optional `--calibrate-live` flag cross-checks the SQLite index against the live
MES Query API (`INFORMATION_SCHEMA.COLUMNS` and read-only row-count estimates)
without modifying any MES data.

Examples:
    # 1) Extract full Designer metadata using a Python interpreter with pyodbc + ACE ODBC:
    D:\\Deepseek\\camstar\\CamstarDesignerMCP\\.venv\\Scripts\\python.exe scripts\\build_designer_schema_index.py ^
        --mdb D:\\Deepseek\\camstar\\CamstarDesignerMCP\\data\\designer\\server_snapshot\\InSite.mdb

    # 2) Optionally calibrate against the live Query API using project venv:
    venv\\Scripts\\python.exe scripts\\build_designer_schema_index.py --calibrate-live
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DB = PROJECT_ROOT / "data" / "designer_schema_index.sqlite3"
DEFAULT_MDB_CANDIDATES = (
    PROJECT_ROOT.parent / "CamstarDesignerMCP" / "data" / "designer" / "server_snapshot" / "InSite.mdb",
    PROJECT_ROOT.parent / "CamstarDesignerMCP" / "data" / "designer" / "server_snapshot" / "Base_InSite.mdb",
)

# High-volume Camstar history / audit / detail tables that should carry a
# large-table hint even before live row-count calibration.
KNOWN_LARGE_TABLES = frozenset({
    "HistoryMainline",
    "HistoryDetails",
    "MoveHistory",
    "MoveInHistory",
    "ThruputHistory",
    "IssueActualsHistory",
    "IssueHistoryDetail",
    "RemovalHistory",
    "RemovalHistoryDetail",
    "DataPointHistory",
    "DataPointHistoryDetail",
    "ParametricDetail",
    "AuditTrailHeader",
    "AuditTrailField",
    "AuditTrailSubEntityInfo",
    "ResourceStatusHistory",
    "CollectSamplingDataHistory",
    "CollectSamplingTestDtlHistory",
    "DefectHistory",
    "DefectHistoryDetail",
    "ChangeQtyHistory",
    "QtyHistoryDetails",
    "HoldReleaseHistory",
    "SplitHistory",
    "SplitHistoryDetails",
    "CombineHistory",
    "CombineHistoryDetail",
    "StartHistoryDetail",
    "ContainerHistory",
    "EventHistory",
    "EventHistoryDetail",
    "HistoryCrossRef",
    "ReversalInfo",
})

_TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+(?:\[?[A-Za-z_][A-Za-z0-9_]*\]?\.)?\[?([A-Za-z_][A-Za-z0-9_]*)\]?",
    re.IGNORECASE,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _clean_text(value: Any, max_len: int = 1000) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_len:
        return text[:max_len].rstrip() + "..."
    return text


def _pick_access_driver() -> str:
    import pyodbc

    drivers = [d for d in pyodbc.drivers() if "access" in d.casefold() and "mdb" in d.casefold()]
    if not drivers:
        raise RuntimeError(
            "未检测到 Microsoft Access ODBC 驱动，请使用安装了 pyodbc 且与 ACE 驱动位数一致的 Python。"
        )
    return drivers[0]


def _init_sqlite_schema(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;

        DROP TABLE IF EXISTS index_meta;
        DROP TABLE IF EXISTS tables;
        DROP TABLE IF EXISTS columns;
        DROP TABLE IF EXISTS relations;
        DROP TABLE IF EXISTS indexes;
        DROP TABLE IF EXISTS enums;
        DROP TABLE IF EXISTS reference_queries;

        CREATE TABLE index_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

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

        CREATE INDEX idx_tables_cdo ON tables(cdo_name);
        CREATE INDEX idx_columns_name ON columns(column_name);
        CREATE INDEX idx_columns_fk ON columns(fk_target_table);
        CREATE INDEX idx_relations_from ON relations(from_table);
        CREATE INDEX idx_relations_to ON relations(to_table);
        CREATE INDEX idx_enums_cdo ON enums(enum_cdo);
        """
    )


def _fetch_all(cur, sql: str) -> list[tuple]:
    return cur.execute(sql).fetchall()


def build_from_mdb(mdb_path: Path, output_db: Path) -> dict[str, Any]:
    import pyodbc

    started = time.perf_counter()
    if not mdb_path.is_file():
        raise FileNotFoundError(f"MDB 文件不存在: {mdb_path}")

    driver = _pick_access_driver()
    conn = pyodbc.connect(
        f"DRIVER={{{driver}}};DBQ={mdb_path};READONLY=1;",
        autocommit=True,
        timeout=30,
    )
    try:
        cur = conn.cursor()

        # 1. Workspaces (active & priority sequence)
        ws_seq: dict[str, int] = {"": 0}
        active_ws: set[str] = {""}
        for code, desc, is_active, seq in _fetch_all(
            cur, "SELECT WorkspaceCode, WorkspaceDescription, IsActive, Sequence FROM [Workspace]"
        ):
            ws = _clean_text(code, 32)
            ws_seq[ws] = int(seq or 0)
            if bool(is_active):
                active_ws.add(ws)

        def ws_priority(code: Any) -> int:
            ws = _clean_text(code, 32)
            return ws_seq.get(ws, 0)

        def is_ws_allowed(code: Any) -> bool:
            ws = _clean_text(code, 32)
            return ws == "" or ws in active_ws

        # 2. Lookup dictionaries
        table_types = {
            int(r[0]): _clean_text(r[1], 64)
            for r in _fetch_all(cur, "SELECT DBTableTypeID, Name FROM [DBTableType]")
        }
        col_usages = {
            int(r[0]): _clean_text(r[1], 64)
            for r in _fetch_all(cur, "SELECT DBColumnUsageId, Name FROM [DBColumnUsage]")
        }
        sql_types = {
            int(r[0]): _clean_text(r[2] or r[1], 64)
            for r in _fetch_all(cur, "SELECT SQLTypeValue, DataTypeDescription, SQLType FROM [SQLDataTypes]")
        }
        db_types = {
            int(r[0]): _clean_text(r[1], 32)
            for r in _fetch_all(cur, "SELECT DBTypeID, DBTypeName FROM [DBType]")
        }

        # 3. Labels (resolve workspace override by highest Sequence)
        labels: dict[int, tuple[int, str]] = {}
        for lid, lval, wcode in _fetch_all(cur, "SELECT LabelID, LabelValue, WorkspaceCode FROM [Labels]"):
            if lid is None or not is_ws_allowed(wcode):
                continue
            lid_int = int(lid)
            prio = ws_priority(wcode)
            val = _clean_text(lval, 200)
            if not val:
                continue
            prev = labels.get(lid_int)
            if prev is None or prio >= prev[0]:
                labels[lid_int] = (prio, val)
        label_map = {k: v[1] for k, v in labels.items()}

        # 4. Physical tables (DBTableDefinition)
        raw_tables: dict[int, dict[str, Any]] = {}
        table_id_by_name: dict[str, int] = {}
        for tid, ttype, tname, tdesc, wcode in _fetch_all(
            cur,
            "SELECT DBTableID, DBTableType, DBTableName, DBTableDescription, WorkspaceCode "
            "FROM [DBTableDefinition]",
        ):
            if tid is None or not tname or not is_ws_allowed(wcode):
                continue
            tid_int = int(tid)
            name = _clean_text(tname, 128)
            prio = ws_priority(wcode)
            prev = raw_tables.get(tid_int)
            if prev is None or prio >= prev["_prio"]:
                raw_tables[tid_int] = {
                    "table_id": tid_int,
                    "table_name": name,
                    "table_type": table_types.get(int(ttype or 0), str(ttype or "")),
                    "description": _clean_text(tdesc, 500),
                    "workspace": _clean_text(wcode, 32),
                    "_prio": prio,
                }
                table_id_by_name[name.casefold()] = tid_int

        # 5. Physical columns (DBColumns)
        raw_cols_by_id: dict[int, dict[str, Any]] = {}
        cols_by_table: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for (
            cid,
            tid,
            cseq,
            cname,
            cdesc,
            stype,
            pkseq,
            usage_id,
            assoc_cid,
            prec,
            scale,
            wcode,
        ) in _fetch_all(
            cur,
            "SELECT DBColumnID, DBTableID, ColumnSequence, ColumnName, ColumnDescription, "
            "SQLTypeValue, PrimaryKeySequence, ColumnUsageId, AssociatedColumnID, "
            "PrecisionValue, Scale, WorkspaceCode FROM [DBColumns]",
        ):
            if cid is None or tid is None or not cname or not is_ws_allowed(wcode):
                continue
            tid_int = int(tid)
            if tid_int not in raw_tables:
                continue
            cid_int = int(cid)
            prio = ws_priority(wcode)
            prev = raw_cols_by_id.get(cid_int)
            if prev is None or prio >= prev["_prio"]:
                raw_cols_by_id[cid_int] = {
                    "column_id": cid_int,
                    "table_id": tid_int,
                    "table_name": raw_tables[tid_int]["table_name"],
                    "column_seq": int(cseq or 0),
                    "column_name": _clean_text(cname, 128),
                    "description": _clean_text(cdesc, 500),
                    "sql_type": sql_types.get(int(stype or 0), str(stype or "")),
                    "pk_seq": int(pkseq or 0),
                    "usage_id": int(usage_id or 0),
                    "usage_name": col_usages.get(int(usage_id or 0), ""),
                    "assoc_col_id": int(assoc_cid or 0),
                    "precision_val": int(prec) if prec is not None else None,
                    "scale_val": int(scale) if scale is not None else None,
                    "_prio": prio,
                }

        for col in raw_cols_by_id.values():
            cols_by_table[col["table_id"]].append(col)

        # Determine primary key column per table
        pk_by_table: dict[int, str] = {}
        for tid_int, col_list in cols_by_table.items():
            col_list.sort(key=lambda c: (c["column_seq"], c["column_name"]))
            pks = [c for c in col_list if c["pk_seq"] > 0]
            pks.sort(key=lambda c: c["pk_seq"])
            if pks:
                pk_by_table[tid_int] = pks[0]["column_name"]
            else:
                inst = [c for c in col_list if c["usage_id"] == 1]
                if inst:
                    pk_by_table[tid_int] = inst[0]["column_name"]

        # 6. Indexes (DBIndexDefinition + DBIndexEntries)
        idx_defs: dict[int, dict[str, Any]] = {}
        for idx_id, idx_name, tid, is_unique, is_disable, wcode in _fetch_all(
            cur,
            "SELECT DBIndexID, DBIndexName, DBTableDefId, IsUnique, IsDisable, WorkspaceCode "
            "FROM [DBIndexDefinition]",
        ):
            if idx_id is None or tid is None or bool(is_disable) or not is_ws_allowed(wcode):
                continue
            tid_int = int(tid)
            if tid_int not in raw_tables:
                continue
            idx_defs[int(idx_id)] = {
                "table_id": tid_int,
                "table_name": raw_tables[tid_int]["table_name"],
                "index_name": _clean_text(idx_name, 128),
                "is_unique": 1 if bool(is_unique) else 0,
                "entries": [],
            }

        indexed_cols: set[tuple[str, str]] = set()
        for idx_id, seq, cid, wcode in _fetch_all(
            cur, "SELECT DBIndexID, Sequence, DBColumnId, WorkspaceCode FROM [DBIndexEntries]"
        ):
            if idx_id is None or cid is None or not is_ws_allowed(wcode):
                continue
            idef = idx_defs.get(int(idx_id))
            col = raw_cols_by_id.get(int(cid))
            if idef and col and col["table_id"] == idef["table_id"]:
                idef["entries"].append((int(seq or 0), col["column_name"]))
                indexed_cols.add((idef["table_name"], col["column_name"]))

        # 7. CDODefinition
        cdos: dict[int, dict[str, Any]] = {}
        cdo_by_name: dict[str, int] = {}
        for cid, pcid, cname, cdesc, deftid, revtid, is_abs, lbl_id, wcode in _fetch_all(
            cur,
            "SELECT CDODefID, ParentCDOID, CDOName, CDODescription, DefaultTableID, "
            "RevisionTypeId, IsAbstract, DisplayNameLabelId, WorkspaceCode FROM [CDODefinition]",
        ):
            if cid is None or not cname or not is_ws_allowed(wcode):
                continue
            cid_int = int(cid)
            name = _clean_text(cname, 128)
            prio = ws_priority(wcode)
            prev = cdos.get(cid_int)
            if prev is None or prio >= prev["_prio"]:
                cdos[cid_int] = {
                    "cdo_id": cid_int,
                    "parent_cdo_id": int(pcid or 0),
                    "cdo_name": name,
                    "description": _clean_text(cdesc, 500),
                    "default_table_id": int(deftid or 0),
                    "revision_type_id": int(revtid or 0),
                    "is_abstract": bool(is_abs),
                    "label_id": int(lbl_id or 0),
                    "display_label": label_map.get(int(lbl_id or 0), ""),
                    "workspace": _clean_text(wcode, 32),
                    "_prio": prio,
                }
                cdo_by_name[name.casefold()] = cid_int

        def cdo_ancestors(cdo_id: int) -> list[int]:
            chain = []
            seen = set()
            cur_id = cdo_id
            while cur_id and cur_id in cdos and cur_id not in seen:
                chain.append(cur_id)
                seen.add(cur_id)
                cur_id = cdos[cur_id]["parent_cdo_id"]
            return chain

        # Identify Enumeration CDOs (descendants of Enumeration + Constants)
        enum_root_id = cdo_by_name.get("enumeration", 0)
        constants_id = cdo_by_name.get("constants", 0)
        enum_cdo_ids: set[int] = set()
        for cid_int in cdos:
            anc = cdo_ancestors(cid_int)
            if (enum_root_id and enum_root_id in anc and cid_int != enum_root_id) or (
                constants_id and cid_int == constants_id
            ):
                enum_cdo_ids.add(cid_int)

        # Map each physical table to its primary CDO (prefer non-abstract, matching name, shallowest/lowest ID)
        cdos_by_table: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for cdo in cdos.values():
            if cdo["default_table_id"] in raw_tables:
                cdos_by_table[cdo["default_table_id"]].append(cdo)

        primary_cdo_by_table: dict[int, dict[str, Any]] = {}
        for tid_int, cdo_list in cdos_by_table.items():
            tname_cf = raw_tables[tid_int]["table_name"].casefold()
            cdo_list.sort(
                key=lambda c: (
                    0 if c["cdo_name"].casefold() == tname_cf else 1,
                    1 if c["is_abstract"] else 0,
                    len(cdo_ancestors(c["cdo_id"])),
                    c["cdo_id"],
                )
            )
            primary_cdo_by_table[tid_int] = cdo_list[0]

        # 8. FieldDefinitions (gives target CDODefID for ObjectRef fields and Enum types)
        field_defs: dict[int, dict[str, Any]] = {}
        for fdid, cpp_id, fdname, fddesc, target_cdo_id, wcode in _fetch_all(
            cur,
            "SELECT FieldDefID, CPPDataTypeID, FieldDefName, Description, CDODefID, WorkspaceCode "
            "FROM [FieldDefinitions]",
        ):
            if fdid is None or not is_ws_allowed(wcode):
                continue
            fdid_int = int(fdid)
            prio = ws_priority(wcode)
            prev = field_defs.get(fdid_int)
            if prev is None or prio >= prev["_prio"]:
                field_defs[fdid_int] = {
                    "field_def_id": fdid_int,
                    "cpp_type_id": int(cpp_id or 0),
                    "field_def_name": _clean_text(fdname, 128),
                    "description": _clean_text(fddesc, 500),
                    "target_cdo_id": int(target_cdo_id or 0),
                    "_prio": prio,
                }

        # 9. CDOFields -> enrich columns, relations, name/revision columns, and enums
        col_enrichment: dict[int, dict[str, Any]] = {}
        enum_rows: dict[tuple[str, str], tuple[str, str]] = {}
        list_table_owners: dict[int, tuple[int, str, str]] = {}  # list_tid -> (owner_tid, field_name, label)
        name_col_by_table: dict[int, str] = {}
        rev_col_by_table: dict[int, str] = {}

        for (
            fid,
            cdo_id,
            fdid,
            cpp_id,
            fname,
            is_list,
            fdesc,
            db_tid,
            db_cid,
            lbl_id,
            is_nonp,
            def_val,
            wcode,
        ) in _fetch_all(
            cur,
            "SELECT FieldID, CDODefID, FieldDefID, CPPDataTypeID, FieldName, IsListType, "
            "FieldDescription, DBTableID, DBColumnID, LabelID, IsNonpersistent, DefaultValue, WorkspaceCode "
            "FROM [CDOFields]",
        ):
            if cdo_id is None or not fname or not is_ws_allowed(wcode):
                continue
            cdo_id_int = int(cdo_id)
            fname_clean = _clean_text(fname, 128)
            lbl_text = label_map.get(int(lbl_id or 0), "")

            # Collect enum/constant members
            if cdo_id_int in enum_cdo_ids:
                cdo_obj = cdos.get(cdo_id_int)
                if cdo_obj and def_val is not None and str(def_val).strip() != "":
                    enum_rows[(cdo_obj["cdo_name"], fname_clean)] = (
                        _clean_text(def_val, 64),
                        lbl_text,
                    )

            if bool(is_nonp):
                continue
            db_cid_int = int(db_cid or 0)
            db_tid_int = int(db_tid or 0)
            if db_cid_int not in raw_cols_by_id:
                continue

            col = raw_cols_by_id[db_cid_int]
            col_tid = col["table_id"]
            fdef = field_defs.get(int(fdid or 0))
            target_cdo_id = fdef["target_cdo_id"] if fdef else 0
            target_cdo = cdos.get(target_cdo_id) if target_cdo_id else None

            # Record list-table ownership so we can link ListTable -> parent InstanceTable
            if raw_tables[col_tid]["table_type"] == "ListTable" and cdo_id_int in cdos:
                owner_tid = cdos[cdo_id_int]["default_table_id"]
                if owner_tid in raw_tables and owner_tid != col_tid:
                    list_table_owners.setdefault(col_tid, (owner_tid, fname_clean, lbl_text))

            # Track canonical Name / Revision columns for each table
            if fname_clean == "Name":
                name_col_by_table.setdefault(col_tid, col["column_name"])
            elif fname_clean == "Revision":
                rev_col_by_table.setdefault(col_tid, col["column_name"])

            # Determine FK target table & enum reference
            fk_table = ""
            fk_cdo = ""
            fk_pk = ""
            enum_ref = ""
            cpp_int = int(cpp_id or 0)

            if target_cdo:
                if target_cdo["cdo_id"] in enum_cdo_ids:
                    enum_ref = target_cdo["cdo_name"]
                elif cpp_int == 5 or col["usage_id"] in (4, 5, 6):
                    # Handle BaseID vs RevisionID column usage accurately
                    eff_cdo = target_cdo
                    if col["usage_id"] == 4 and target_cdo["revision_type_id"] in cdos:
                        # If target_cdo is RevisionedObject, switch to its Base CDO
                        rev_partner = cdos[target_cdo["revision_type_id"]]
                        if rev_partner["cdo_name"].endswith("Base"):
                            eff_cdo = rev_partner
                    elif col["usage_id"] == 5 and target_cdo["cdo_name"].endswith("Base") and target_cdo["revision_type_id"] in cdos:
                        eff_cdo = cdos[target_cdo["revision_type_id"]]

                    eff_tid = eff_cdo["default_table_id"]
                    if eff_tid in raw_tables:
                        fk_table = raw_tables[eff_tid]["table_name"]
                        fk_cdo = eff_cdo["cdo_name"]
                        fk_pk = pk_by_table.get(eff_tid, "")
                    elif not eff_cdo["is_abstract"]:
                        fk_cdo = eff_cdo["cdo_name"]

            # Prefer enrichment from the table's primary CDO (or one with FK info)
            is_primary = (
                primary_cdo_by_table.get(col_tid, {}).get("cdo_id") == cdo_id_int
            )
            score = (
                (4 if is_primary else 0)
                + (2 if fk_table else 0)
                + (1 if lbl_text else 0)
                + (1 if fdesc else 0)
            )
            prev = col_enrichment.get(db_cid_int)
            if prev is None or score > prev["_score"]:
                col_enrichment[db_cid_int] = {
                    "cdo_field_name": fname_clean,
                    "field_description": _clean_text(fdesc or (fdef["description"] if fdef else ""), 500),
                    "display_label": lbl_text,
                    "fk_target_table": fk_table,
                    "fk_target_cdo": fk_cdo,
                    "fk_target_pk": fk_pk,
                    "enum_cdo": enum_ref,
                    "is_list": 1 if bool(is_list) else 0,
                    "_score": score,
                }

        # Second pass: resolve BaseID columns via AssociatedColumnID when CDOFields only mapped RevisionID
        for cid_int, col in raw_cols_by_id.items():
            enr = col_enrichment.get(cid_int)
            if enr and enr.get("fk_target_table"):
                continue
            assoc_id = col["assoc_col_id"]
            if col["usage_id"] in (4, 5) and assoc_id in col_enrichment:
                assoc_enr = col_enrichment[assoc_id]
                assoc_cdo_name = assoc_enr.get("fk_target_cdo", "")
                assoc_cdo_id = cdo_by_name.get(assoc_cdo_name.casefold(), 0)
                if assoc_cdo_id and cdos[assoc_cdo_id]["revision_type_id"] in cdos:
                    partner = cdos[cdos[assoc_cdo_id]["revision_type_id"]]
                    pt_id = partner["default_table_id"]
                    if pt_id in raw_tables:
                        col_enrichment[cid_int] = {
                            "cdo_field_name": (enr["cdo_field_name"] if enr else ""),
                            "field_description": (enr["field_description"] if enr else ""),
                            "display_label": (enr["display_label"] if enr else assoc_enr.get("display_label", "")),
                            "fk_target_table": raw_tables[pt_id]["table_name"],
                            "fk_target_cdo": partner["cdo_name"],
                            "fk_target_pk": pk_by_table.get(pt_id, ""),
                            "enum_cdo": "",
                            "is_list": 0,
                            "_score": 1,
                        }

        # Third pass: for explicit FK-usage columns (usage_id in 4,5,6) whose CDO field
        # points to an abstract base (e.g. Subentity.Parent -> BaseObject), match by
        # unique InstanceTable primary-key column name (e.g. HistoryMainlineId, ComponentIssueHistoryId).
        unique_pk_owner: dict[str, list[int]] = defaultdict(list)
        for tid_int, pk_name in pk_by_table.items():
            if raw_tables[tid_int]["table_type"] == "InstanceTable" and pk_name:
                unique_pk_owner[pk_name.casefold()].append(tid_int)

        _IGNORED_GENERIC_PK_FKS = frozenset({"txnid", "historyid", "integrationtxnid", "changecount"})
        for cid_int, col in raw_cols_by_id.items():
            if col["usage_id"] not in (4, 5, 6) or col["pk_seq"] > 0:
                continue
            if col["column_name"].casefold() in _IGNORED_GENERIC_PK_FKS:
                continue
            enr = col_enrichment.get(cid_int)
            if enr and enr.get("fk_target_table"):
                continue
            owners = unique_pk_owner.get(col["column_name"].casefold(), [])
            if len(owners) == 1 and owners[0] != col["table_id"]:
                target_tid = owners[0]
                target_cdo = primary_cdo_by_table.get(target_tid)
                col_enrichment[cid_int] = {
                    "cdo_field_name": (enr["cdo_field_name"] if enr else ""),
                    "field_description": (enr["field_description"] if enr else ""),
                    "display_label": (enr["display_label"] if enr else (target_cdo["display_label"] if target_cdo else "")),
                    "fk_target_table": raw_tables[target_tid]["table_name"],
                    "fk_target_cdo": (target_cdo["cdo_name"] if target_cdo else ""),
                    "fk_target_pk": pk_by_table[target_tid],
                    "enum_cdo": (enr["enum_cdo"] if enr else ""),
                    "is_list": (enr["is_list"] if enr else 0),
                    "_score": 1,
                }

        # 10. Reference official SQL queries (QueryDef + QueryText)
        qdefs: dict[int, tuple[str, str]] = {}
        for qid, qname, qdesc, wcode in _fetch_all(
            cur, "SELECT QueryDefID, Name, Description, WorkspaceCode FROM [QueryDef]"
        ):
            if qid is None or not qname or not is_ws_allowed(wcode):
                continue
            qdefs[int(qid)] = (_clean_text(qname, 128), _clean_text(qdesc, 400))

        # Prefer DBTypeID=1 (SQLServer), fallback to 0 (Generic)
        qtexts: dict[int, tuple[int, str, str]] = {}
        for qid, dbtype_id, qtext, wcode in _fetch_all(
            cur, "SELECT QueryDefID, DBTypeID, QueryText, WorkspaceCode FROM [QueryText]"
        ):
            if qid is None or not qtext or not is_ws_allowed(wcode):
                continue
            dt = int(dbtype_id or 0)
            if dt not in (0, 1):
                continue
            qid_int = int(qid)
            if qid_int not in qdefs:
                continue
            rank = 2 if dt == 1 else 1
            prev = qtexts.get(qid_int)
            if prev is None or rank > prev[0]:
                qtexts[qid_int] = (rank, db_types.get(dt, str(dt)), _clean_text(qtext, 3000))

    finally:
        conn.close()

    # 11. Assemble normalized tables, columns, relations, indexes, enums, queries into SQLite
    output_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = output_db.with_suffix(output_db.suffix + ".tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    db = sqlite3.connect(tmp_db)
    try:
        _init_sqlite_schema(db)

        known_table_names = {t["table_name"].casefold(): t["table_name"] for t in raw_tables.values()}
        table_rows = []
        relations_set: dict[tuple[str, str, str, str], tuple[str, str, str]] = {}

        for tid_int, tinfo in sorted(raw_tables.items(), key=lambda kv: kv[1]["table_name"].casefold()):
            tname = tinfo["table_name"]
            cdo = primary_cdo_by_table.get(tid_int)
            cdo_name = cdo["cdo_name"] if cdo else ""
            cdo_id = cdo["cdo_id"] if cdo else None
            parent_cdo = (
                cdos[cdo["parent_cdo_id"]]["cdo_name"]
                if cdo and cdo["parent_cdo_id"] in cdos
                else ""
            )

            base_table = ""
            revision_table = ""
            if cdo and cdo["revision_type_id"] in cdos:
                partner = cdos[cdo["revision_type_id"]]
                partner_tid = partner["default_table_id"]
                if partner_tid in raw_tables:
                    partner_tname = raw_tables[partner_tid]["table_name"]
                    if cdo_name.endswith("Base") and not partner["cdo_name"].endswith("Base"):
                        revision_table = partner_tname
                    elif not cdo_name.endswith("Base") and partner["cdo_name"].endswith("Base"):
                        base_table = partner_tname

            pk_col = pk_by_table.get(tid_int, "")
            # Name column heuristic fallback
            name_col = name_col_by_table.get(tid_int, "")
            rev_col = rev_col_by_table.get(tid_int, "")
            col_names = [c["column_name"] for c in cols_by_table.get(tid_int, [])]
            if not name_col:
                for cand in (f"{tname}Name", f"{cdo_name}Name", "Name", f"{tname.removesuffix('Base')}Name"):
                    if cand in col_names:
                        name_col = cand
                        break
            if not rev_col:
                for cand in (f"{tname}Revision", f"{cdo_name}Revision", "Revision"):
                    if cand in col_names:
                        rev_col = cand
                        break

            display_label = (cdo["display_label"] if cdo else "") or tname
            desc = tinfo["description"] or (cdo["description"] if cdo else "")
            is_large = 1 if (tname in KNOWN_LARGE_TABLES or tinfo["table_type"] == "RITable") else 0

            table_rows.append((
                tname,
                tid_int,
                tinfo["table_type"],
                cdo_name,
                cdo_id,
                parent_cdo,
                base_table,
                revision_table,
                pk_col,
                name_col,
                rev_col,
                display_label,
                desc,
                tinfo["workspace"],
                is_large,
                len(col_names),
            ))

            # Add Base <-> Revision structural link if matching column exists
            if base_table:
                base_pk = pk_by_table.get(table_id_by_name.get(base_table.casefold(), -1), "")
                if base_pk and base_pk in col_names:
                    relations_set[(tname, base_pk, base_table, base_pk)] = (
                        "base_rev",
                        "Base",
                        f"{tname} -> {base_table}",
                    )
            if revision_table and "RevOfRcdId" in col_names:
                rev_pk = pk_by_table.get(table_id_by_name.get(revision_table.casefold(), -1), "")
                if rev_pk:
                    relations_set[(tname, "RevOfRcdId", revision_table, rev_pk)] = (
                        "base_rev",
                        "RevOfRcd",
                        f"{tname} RevOfRcd -> {revision_table}",
                    )

            # Add ListTable -> Owner InstanceTable relation
            if tid_int in list_table_owners and pk_col:
                owner_tid, owner_field, owner_label = list_table_owners[tid_int]
                owner_tname = raw_tables[owner_tid]["table_name"]
                owner_pk = pk_by_table.get(owner_tid, "")
                if owner_pk:
                    relations_set[(tname, pk_col, owner_tname, owner_pk)] = (
                        "list_child",
                        owner_field,
                        owner_label or owner_field,
                    )

        db.executemany(
            """
            INSERT INTO tables (
                table_name, table_id, table_type, cdo_name, cdo_id, parent_cdo,
                base_table, revision_table, pk_column, name_column, revision_column,
                display_label, description, workspace, is_large_hint, column_count
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            table_rows,
        )

        # Insert columns and collect FK relations
        col_rows = []
        for tid_int, col_list in cols_by_table.items():
            tname = raw_tables[tid_int]["table_name"]
            seen_col_names: set[str] = set()
            for col in col_list:
                cname = col["column_name"]
                if cname.casefold() in seen_col_names:
                    continue
                seen_col_names.add(cname.casefold())
                enr = col_enrichment.get(col["column_id"], {})
                fk_table = enr.get("fk_target_table", "")
                fk_cdo = enr.get("fk_target_cdo", "")
                fk_pk = enr.get("fk_target_pk", "")

                # Do not treat a table's own InstanceId PK as a self-FK unless it is a non-PK column
                is_pk = 1 if col["pk_seq"] > 0 else 0
                if is_pk and fk_table.casefold() == tname.casefold():
                    fk_table = ""
                    fk_pk = ""

                if fk_table and fk_pk:
                    rel_kind = "self_ref" if fk_table.casefold() == tname.casefold() else "fk"
                    relations_set.setdefault(
                        (tname, cname, fk_table, fk_pk),
                        (rel_kind, enr.get("cdo_field_name", ""), enr.get("display_label", "")),
                    )

                col_rows.append((
                    tname,
                    cname,
                    col["column_id"],
                    col["column_seq"],
                    col["sql_type"],
                    col["precision_val"],
                    col["scale_val"],
                    is_pk,
                    col["pk_seq"],
                    col["usage_id"],
                    col["usage_name"],
                    enr.get("cdo_field_name", ""),
                    enr.get("field_description", "") or col["description"],
                    enr.get("display_label", ""),
                    fk_table,
                    fk_cdo,
                    fk_pk,
                    enr.get("enum_cdo", ""),
                    enr.get("is_list", 0),
                    1 if (tname, cname) in indexed_cols or is_pk else 0,
                ))

        db.executemany(
            """
            INSERT INTO columns (
                table_name, column_name, column_id, column_seq, sql_type,
                precision_val, scale_val, is_pk, pk_seq, usage_id, usage_name,
                cdo_field_name, field_description, display_label,
                fk_target_table, fk_target_cdo, fk_target_pk, enum_cdo,
                is_list, is_indexed
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            col_rows,
        )

        db.executemany(
            """
            INSERT INTO relations (
                from_table, from_column, to_table, to_column,
                relation_kind, cdo_field_name, label
            ) VALUES (?,?,?,?,?,?,?)
            """,
            [
                (ft, fc, tt, tc, kind, cf, lbl)
                for (ft, fc, tt, tc), (kind, cf, lbl) in sorted(relations_set.items())
            ],
        )

        # Insert indexes
        idx_rows = []
        seen_idx: set[tuple[str, str]] = set()
        for idef in idx_defs.values():
            entries = sorted(idef["entries"], key=lambda x: x[0])
            if not entries:
                continue
            key = (idef["table_name"], idef["index_name"])
            if key in seen_idx:
                continue
            seen_idx.add(key)
            idx_rows.append((
                idef["table_name"],
                idef["index_name"],
                idef["is_unique"],
                json.dumps([c for _, c in entries], ensure_ascii=False),
            ))
        db.executemany(
            "INSERT INTO indexes (table_name, index_name, is_unique, columns_json) VALUES (?,?,?,?)",
            idx_rows,
        )

        # Insert enums
        db.executemany(
            "INSERT INTO enums (enum_cdo, member_name, member_value, display_label) VALUES (?,?,?,?)",
            [(ec, mn, mv, ml) for (ec, mn), (mv, ml) in sorted(enum_rows.items())],
        )

        # Insert official reference SQL queries
        q_rows = []
        seen_qnames: set[str] = set()
        for qid_int, (_, db_type_name, qtext) in qtexts.items():
            qname, qdesc = qdefs[qid_int]
            if qname.casefold() in seen_qnames:
                continue
            seen_qnames.add(qname.casefold())
            referenced = []
            seen_t = set()
            for m in _TABLE_REF_RE.finditer(qtext):
                cand = known_table_names.get(m.group(1).casefold())
                if cand and cand not in seen_t:
                    referenced.append(cand)
                    seen_t.add(cand)
            q_rows.append((
                qname,
                qdesc,
                db_type_name,
                qtext,
                json.dumps(referenced, ensure_ascii=False),
            ))
        db.executemany(
            "INSERT INTO reference_queries (query_name, description, db_type, query_text, tables_json) VALUES (?,?,?,?,?)",
            q_rows,
        )

        summary = {
            "source_mdb": str(mdb_path),
            "source_sha256": _sha256_file(mdb_path),
            "built_at_utc": datetime.now(timezone.utc).isoformat(),
            "active_workspaces": sorted(w for w in active_ws if w),
            "table_count": len(table_rows),
            "column_count": len(col_rows),
            "relation_count": len(relations_set),
            "index_count": len(idx_rows),
            "enum_entry_count": len(enum_rows),
            "reference_query_count": len(q_rows),
            "elapsed_seconds": round(time.perf_counter() - started, 2),
        }
        db.executemany(
            "INSERT INTO index_meta (key, value) VALUES (?,?)",
            [(k, json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v) for k, v in summary.items()],
        )
        db.commit()
    finally:
        db.close()

    if output_db.exists():
        output_db.unlink()
    tmp_db.replace(output_db)
    return summary


async def calibrate_live(output_db: Path) -> dict[str, Any]:
    """Read-only calibration of `live_exists` and approximate row counts via Query API."""
    sys.path.insert(0, str(PROJECT_ROOT))
    from core import read_catalog as catalog

    if not output_db.is_file():
        raise FileNotFoundError(f"认知索引库不存在: {output_db}，请先使用 --mdb 构建。")

    col_rows = await catalog.sql_rows(
        "SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA='dbo'"
    )
    live_tables: set[str] = set()
    live_cols: set[tuple[str, str]] = set()
    for r in col_rows:
        t = str(r.get("TABLE_NAME") or "").strip()
        c = str(r.get("COLUMN_NAME") or "").strip()
        if t:
            live_tables.add(t.casefold())
            if c:
                live_cols.add((t.casefold(), c.casefold()))

    # Best-effort fast approximate row counts (read-only DMV; degrades gracefully if permission denied)
    row_counts: dict[str, int] = {}
    try:
        stat_rows = await catalog.sql_rows(
            "SELECT t.name AS TABLE_NAME, SUM(p.rows) AS ROW_CNT "
            "FROM sys.tables t INNER JOIN sys.partitions p ON t.object_id = p.object_id "
            "WHERE p.index_id IN (0, 1) GROUP BY t.name"
        )
        for r in stat_rows:
            t = str(r.get("TABLE_NAME") or "").strip()
            if t and r.get("ROW_CNT") is not None:
                row_counts[t.casefold()] = int(r["ROW_CNT"])
    except Exception:
        pass

    with sqlite3.connect(output_db) as db:
        db.execute("UPDATE tables SET live_exists = 0, live_row_estimate = -1")
        db.execute("UPDATE columns SET live_exists = 0")

        existing_tables = [r[0] for r in db.execute("SELECT table_name FROM tables").fetchall()]
        matched_tables = 0
        nonempty_tables = 0
        for tname in existing_tables:
            cf = tname.casefold()
            if cf in live_tables:
                matched_tables += 1
                cnt = row_counts.get(cf, -1)
                if cnt > 0:
                    nonempty_tables += 1
                large = 1 if (cnt >= 100_000 or tname in KNOWN_LARGE_TABLES) else None
                if large is not None:
                    db.execute(
                        "UPDATE tables SET live_exists = 1, live_row_estimate = ?, is_large_hint = MAX(is_large_hint, ?) WHERE table_name = ?",
                        (cnt, large, tname),
                    )
                else:
                    db.execute(
                        "UPDATE tables SET live_exists = 1, live_row_estimate = ? WHERE table_name = ?",
                        (cnt, tname),
                    )

        existing_cols = db.execute("SELECT table_name, column_name FROM columns").fetchall()
        matched_cols = 0
        updates = []
        for tname, cname in existing_cols:
            if (tname.casefold(), cname.casefold()) in live_cols:
                matched_cols += 1
                updates.append((tname, cname))
        db.executemany("UPDATE columns SET live_exists = 1 WHERE table_name = ? AND column_name = ?", updates)

        result = {
            "calibrated_at_utc": datetime.now(timezone.utc).isoformat(),
            "live_tables_seen": len(live_tables),
            "matched_tables": matched_tables,
            "matched_columns": matched_cols,
            "row_stats_available": bool(row_counts),
            "nonempty_tables": nonempty_tables,
        }
        db.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('live_calibration', ?)",
            (json.dumps(result, ensure_ascii=False),),
        )
        db.commit()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Designer full-table SQL cognition SQLite index.")
    parser.add_argument("--mdb", type=Path, help="Path to Designer InSite.mdb / Base_InSite.mdb")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DB, help="Output SQLite path")
    parser.add_argument(
        "--calibrate-live",
        action="store_true",
        help="Calibrate existing SQLite index against live MES Query API (read-only)",
    )
    args = parser.parse_args()

    if not args.mdb and not args.calibrate_live:
        for cand in DEFAULT_MDB_CANDIDATES:
            if cand.is_file():
                args.mdb = cand
                break
        if not args.mdb:
            parser.error("请通过 --mdb 指定 InSite.mdb 路径，或使用 --calibrate-live 校准现有索引。")

    if args.mdb:
        summary = build_from_mdb(args.mdb.resolve(), args.output.resolve())
        print(json.dumps({"stage": "mdb_extract", **summary}, ensure_ascii=False, indent=2))

    if args.calibrate_live:
        cal = asyncio.run(calibrate_live(args.output.resolve()))
        print(json.dumps({"stage": "live_calibration", **cal}, ensure_ascii=False, indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
