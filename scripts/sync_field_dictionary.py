"""Sync and preheat the local SQLite bilingual Camstar field dictionary.

Usage:
    # 1. Seed from local Swagger + built-in MES glossary + live Camstar CDOFields/Labels (read-only)
    python -m scripts.sync_field_dictionary

    # 2. Also batch-translate remaining English-only fields to Chinese via configured LLM
    python -m scripts.sync_field_dictionary --translate --max-translate 600

    # 3. Offline seed only (no Camstar network calls)
    python -m scripts.sync_field_dictionary --offline

    # 4. Export / import manual overrides (imported entries are marked locked=1)
    python -m scripts.sync_field_dictionary --export-json field_dict_backup.json
    python -m scripts.sync_field_dictionary --import-json field_dict_overrides.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from core.auth import generate_camstar_auth_token
from core.field_dictionary import (
    CORE_CAMSTAR_CDOS,
    STORE,
    FieldDictionaryStore,
    _clean_doc_text,
    _schema_to_cdo_key,
)
from core.http_client import _ssl_verify


async def sync_from_camstar_db(
    store: FieldDictionaryStore,
    cdo_names: tuple[str, ...] = CORE_CAMSTAR_CDOS,
) -> dict[str, int]:
    """Read-only sync of CDODefinition + CDOFields + Labels + FieldDefinitions into SQLite."""
    tok = generate_camstar_auth_token(config.CAMSTAR_USERNAME, config.CAMSTAR_PASSWORD)
    headers = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    query_url = f"{config.CAMSTAR_QUERY_BASE_URL.rstrip('/')}/api/AdHoc"

    async def adhoc(sql: str) -> list[dict[str, Any]]:
        resp = await client.post(query_url, headers=headers, json={"QueryText": sql})
        if resp.status_code != 200:
            raise RuntimeError(f"Camstar AdHoc HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        return data if isinstance(data, list) else []

    async with httpx.AsyncClient(
        timeout=max(config.CAMSTAR_TIMEOUT, 30),
        verify=_ssl_verify(),
        trust_env=config.CAMSTAR_TRUST_ENV,
    ) as client:
        # 1. Fetch all CDO definitions (compact 2-column table) to resolve inheritance chains
        cdo_rows = await adhoc("SELECT CDODefID, ParentCDOID, CDOName FROM CDODefinition")
        id_to_cdo: dict[int, tuple[int, str]] = {}
        name_to_id: dict[str, int] = {}
        for r in cdo_rows:
            try:
                cid = int(r["CDODefID"])
                pid = int(r.get("ParentCDOID") or 0)
            except (TypeError, ValueError):
                continue
            cname = str(r.get("CDOName") or "").strip()
            if not cname:
                continue
            id_to_cdo[cid] = (pid, cname)
            name_to_id[cname.lower()] = cid

        # Map each target CDO -> list of [self_id, parent_id, grandparent_id, ...]
        target_chains: dict[str, list[int]] = {}
        needed_ids: set[int] = set()
        for cname in cdo_names:
            cid = name_to_id.get(cname.lower())
            if not cid:
                continue
            chain: list[int] = []
            cur = cid
            seen: set[int] = set()
            while cur and cur not in seen and cur in id_to_cdo:
                seen.add(cur)
                chain.append(cur)
                needed_ids.add(cur)
                cur = id_to_cdo[cur][0]
            target_chains[cname] = chain

        if not needed_ids:
            return {"cdos_matched": 0, "fields_fetched": 0, "rows_upserted": 0}

        # 2. Fetch CDOFields + Labels + FieldDefinitions in chunks of 30 CDODefIDs
        id_list = sorted(needed_ids)
        fields_by_cdo_id: dict[int, list[dict[str, Any]]] = {}
        total_fetched = 0
        for idx in range(0, len(id_list), 30):
            chunk = id_list[idx : idx + 30]
            in_clause = ",".join(str(x) for x in chunk)
            sql = (
                "SELECT f.CDODefID, f.FieldName, l.LabelValue AS Label, "
                "f.FieldDescription, fd.Description AS DefDesc "
                "FROM CDOFields f "
                "LEFT JOIN Labels l ON l.LabelID = f.LabelID "
                "LEFT JOIN FieldDefinitions fd ON fd.FieldDefID = f.FieldDefID "
                f"WHERE f.CDODefID IN ({in_clause})"
            )
            batch = await adhoc(sql)
            total_fetched += len(batch)
            for row in batch:
                try:
                    cid = int(row["CDODefID"])
                except (TypeError, ValueError):
                    continue
                fields_by_cdo_id.setdefault(cid, []).append(row)

    # 3. Materialize inherited fields onto each canonical CDO key (child overrides parent)
    entries: list[dict[str, Any]] = []
    for cname, chain in target_chains.items():
        canonical = _schema_to_cdo_key(cname)
        merged: dict[str, dict[str, Any]] = {}
        # Walk from root ancestor down to concrete CDO so child metadata wins
        for cid in reversed(chain):
            for row in fields_by_cdo_id.get(cid, ()):
                fname = str(row.get("FieldName") or "").strip()
                if not fname:
                    continue
                fkey = fname.lower()
                label_en = _clean_doc_text(str(row.get("Label") or ""))
                desc_en = _clean_doc_text(str(row.get("FieldDescription") or "")) or _clean_doc_text(
                    str(row.get("DefDesc") or "")
                )
                prev = merged.get(fkey)
                if prev is None:
                    merged[fkey] = {
                        "cdo_name": canonical,
                        "field_name": fname,
                        "display_field": fname,
                        "label_en": label_en,
                        "desc_en": desc_en,
                        "cdo_def_id": chain[0],
                        "source": "camstar_db",
                    }
                else:
                    if label_en:
                        prev["label_en"] = label_en
                    if desc_en:
                        prev["desc_en"] = desc_en
        entries.extend(merged.values())

    upserted = store.upsert_entries(entries, preserve_locked=True)
    return {
        "cdos_matched": len(target_chains),
        "fields_fetched": total_fetched,
        "rows_upserted": upserted,
    }


async def batch_translate_missing(
    store: FieldDictionaryStore,
    *,
    max_items: int = 400,
    batch_size: int = 35,
    cdo_filter: set[str] | None = None,
) -> int:
    """Offline batch-translate English-only SQLite entries to Chinese using configured LLM."""
    if not config.LLM_API_KEY:
        print("[WARN] LLM_API_KEY 未配置，跳过批量中文翻译。", file=sys.stderr)
        return 0
    from openai import AsyncOpenAI

    pending = store.list_untranslated(limit=max_items, cdo_names=cdo_filter)
    if not pending:
        return 0

    client = AsyncOpenAI(
        api_key=config.LLM_API_KEY,
        base_url=config.LLM_BASE_URL,
        timeout=max(config.LLM_TIMEOUT, 60.0),
        max_retries=1,
    )
    translated_total = 0
    for i in range(0, len(pending), batch_size):
        chunk = pending[i : i + batch_size]
        payload = [
            {
                "id": idx,
                "cdo": item["cdo_name"],
                "field": item["display_field"] or item["field_name"],
                "label_en": item["label_en"],
                "desc_en": item["desc_en"],
            }
            for idx, item in enumerate(chunk)
        ]
        prompt = (
            "你是西门子 Opcenter Execution (Camstar) MES 专家。请将以下字段列表的英文名称和说明翻译为简洁、专业的简体中文。\n"
            "要求：\n"
            "1. 严格输出合法 JSON 数组，不要输出任何额外文字或 markdown 代码块标记。\n"
            "2. 每项格式：{\"id\": 原编号, \"label_zh\": \"简洁中文名称(2-12字)\", \"desc_zh\": \"准确中文说明(10-45字)\"}。\n"
            "3. 专业术语保持一致（如 Container=容器, Spec=工艺规范, Workflow=工艺路线, MfgOrder=生产工单, BOM=物料清单, Rework=返工, Kitting=齐套, Thruput=吞吐量, Hold=挂起, ESig=电子签名, WIP=在制）。\n"
            "4. 若原 desc_en 为空，desc_zh 可留空字符串。\n\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        try:
            resp = await client.chat.completions.create(
                model=config.LLM_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
            )
            content = (resp.choices[0].message.content or "").strip()
            if content.startswith("```"):
                content = content.strip("`").lstrip("json").strip()
            parsed = json.loads(content)
            if not isinstance(parsed, list):
                continue
        except Exception as exc:
            print(f"[WARN] Batch {i // batch_size + 1} translation failed: {exc}", file=sys.stderr)
            continue

        updates: list[dict[str, Any]] = []
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("id")
            if not isinstance(idx, int) or not 0 <= idx < len(chunk):
                continue
            src = chunk[idx]
            l_zh = str(entry.get("label_zh") or "").strip()
            d_zh = str(entry.get("desc_zh") or "").strip()
            if not (l_zh or d_zh):
                continue
            updates.append(
                {
                    "cdo_name": src["cdo_name"],
                    "field_name": src["field_name"],
                    "display_field": src["display_field"],
                    "label_zh": l_zh or src["label_zh"],
                    "desc_zh": d_zh or src["desc_zh"],
                    "source": "llm_cached",
                }
            )
        translated_total += store.upsert_entries(updates, preserve_locked=True)
        print(f"  [translate] batch {i // batch_size + 1}: +{len(updates)} entries")

    return translated_total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync & preheat SQLite Camstar bilingual field dictionary.")
    parser.add_argument("--offline", action="store_true", help="Seed only from local Swagger & built-in glossary (no Camstar calls).")
    parser.add_argument("--translate", action="store_true", help="Batch-translate remaining English-only entries to Chinese via LLM.")
    parser.add_argument("--max-translate", type=int, default=400, help="Maximum untranslated entries to translate in one run (default: 400).")
    parser.add_argument("--cdos", default="", help="Optional comma-separated CDO names to translate (e.g. mfgorder,spec,product).")
    parser.add_argument("--export-json", default="", help="Export current SQLite dictionary to a JSON file.")
    parser.add_argument("--import-json", default="", help="Import manual overrides from JSON (marks imported rows locked=1).")
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    if args.import_json:
        raw = json.loads(Path(args.import_json).read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("entries", [])
        for item in items:
            item["locked"] = 1
            item.setdefault("source", "manual")
        n = STORE.upsert_entries(items, preserve_locked=False)
        print(f"Imported {n} locked manual entries from {args.import_json}")
        return 0

    seeded = STORE.seed_offline_defaults(include_swagger=True)
    print(f"[1/3] Offline Swagger + built-in MES glossary seeded: {seeded} entries")

    if not args.offline:
        res = asyncio.run(sync_from_camstar_db(STORE))
        print(
            f"[2/3] Live Camstar DB synced: {res['cdos_matched']} CDOs, "
            f"{res['fields_fetched']} raw fields -> {res['rows_upserted']} entries"
        )
    else:
        print("[2/3] Skipped live Camstar DB sync (--offline)")

    if args.translate:
        cdo_filter = {c.strip().lower() for c in args.cdos.split(",") if c.strip()} or None
        translated = asyncio.run(
            batch_translate_missing(STORE, max_items=args.max_translate, cdo_filter=cdo_filter)
        )
        print(f"[3/3] Batch LLM translation cached in SQLite: {translated} entries")
    else:
        print("[3/3] Skipped LLM translation (pass --translate to preheat Chinese for long-tail fields)")

    if args.export_json:
        cache = STORE._ensure_loaded()
        exported = [
            {
                "cdo_name": cdo,
                "field_name": fname,
                "label_zh": info.label_zh,
                "label_en": info.label_en,
                "desc_zh": info.desc_zh,
                "desc_en": info.desc_en,
                "source": info.source,
            }
            for (cdo, fname), info in sorted(cache.items())
        ]
        Path(args.export_json).write_text(json.dumps(exported, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Exported {len(exported)} entries to {args.export_json}")

    st = STORE.stats()
    print(
        f"Done in {time.monotonic() - t0:.2f}s | SQLite: {STORE.path} | "
        f"total={st['total_entries']}, with_zh={st['with_zh']}, with_en={st['with_en']}, cdos={st['cdo_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
