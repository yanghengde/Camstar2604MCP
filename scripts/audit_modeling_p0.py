"""GET-only Modeling P0 review. No business rows, credentials or hostnames in output."""
import asyncio
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import CAMSTAR_BASE_URL, CAMSTAR_TRUST_ENV
from core.http_client import get_headers
from scripts.audit_surrounding_contracts import sanitize

FILES = {
    "MfgLines": "modeling-mfglines-swagger.json",
    "UOMs": "modeling-uoms-swagger.json",
    **{g: f"extensions/Modeling-{g}.json" for g in (
        "Resources", "DataCollectionDefs", "UserDataCollectionDefs", "DataPointCollectionDefs")},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def summarize(doc, name):
    paths = doc["paths"]
    root = "/api/" + name
    count = paths[root + "/$count"]["get"]["responses"]["200"]
    selection = paths[root + "/RequestSelectionValues"]["post"]
    body = selection.get("requestBody", {})
    ref = body.get("content", {}).get("application/json", {}).get("schema", {}).get("$ref", "")
    schema = doc["components"]["schemas"].get(ref.split("/")[-1], {})
    return {
        "openapi": doc["openapi"], "version": doc["info"]["version"],
        "normalized_sha256": digest(sanitize(doc)),
        "operations": sorted({m.upper() + " " + p.replace("({key})", "/{key}")
                              for p, ops in paths.items() for m in ops
                              if m in {"get", "post", "patch", "put", "delete"}}),
        "count_response": count.get("content", {}).get("application/json", {}).get("schema"),
        "selection_query": [p["name"] for p in selection.get("parameters", []) if p["in"] == "query"],
        "selection_body_required": body.get("required", False),
        "selection_schema": ref, "schema_required_fields": schema.get("required", []),
        "selection_response": selection["responses"]["200"].get("content", {}).get("application/json", {}).get("schema"),
    }


def index_diff(response, old):
    match = re.search(r"var configObject\s*=\s*JSON.parse\('(.*?)'\);", response.text, re.S)
    if not match:
        raise ValueError("index format")
    groups = {item["name"] for item in json.loads(match[1])["urls"]}
    if not groups:
        raise ValueError("empty index")
    return {"count": len(groups), "groups_sha256": digest(sorted(groups)),
            "added": sorted(groups - old), "removed": sorted(old - groups),
            "listed": {name: name in groups for name in FILES}}


def metadata(response):
    xml = ET.fromstring(response.content)
    types = {e.get("Name"): e for e in xml.findall(".//{*}EntityType")}
    if not types:
        raise ValueError("missing entity types")
    result = {}
    for entity in xml.findall(".//{*}EntitySet"):
        name = entity.get("Name")
        if name in FILES:
            kind = entity.attrib["EntityType"].split(".")[-1]
            definition = types[kind]
            result[name] = {"type": kind, "base": definition.get("BaseType"),
                            "abstract": definition.get("Abstract", "false").lower() == "true"}
    return {"entity_sets": result}


def count_shape(response):
    value = response.json()
    if type(value) is int and value >= 0:
        return {"shape": "integer"}
    if isinstance(value, str) and value.isdecimal():
        return {"shape": "numeric_string"}
    raise ValueError("unexpected count")


async def audit(client):
    historical = json.loads((ROOT / "docs/core-capability-gaps.json").read_text(encoding="utf-8"))
    old = set(historical["catalogs"]["Modeling"]["groups"])
    report = {"checked_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
              "method": "GET", "baseline_date": historical["checked_at"], "baseline_groups": len(old),
              "targets": {}}
    limit = asyncio.Semaphore(4)

    async def read(path, parse):
        evidence = {"path": path}
        try:
            async with limit:
                response = await client.get(path)
            evidence["status"] = response.status_code
            if response.status_code == 200:
                evidence.update(parse(response))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as exc:
            evidence["error"] = type(exc).__name__
        return evidence

    async def target(name, filename):
        source = ROOT / "Swagger" / filename
        local = summarize(json.loads(source.read_text(encoding="utf-8-sig")), name)
        live = await read(f"swagger/{name}/swagger.json", lambda r: summarize(r.json(), name))
        diff = None
        if "normalized_sha256" in live:
            diff = [k for k in local if live[k] != local[k]]
        return {"file": filename, "baseline_listed": name in old, "local": local,
                "live": live, "changed_fields": diff}

    report["index"], report["metadata"], *results = await asyncio.gather(
        read("swagger/index.html", lambda r: index_diff(r, old)),
        read("api/$metadata", metadata), *(target(g, f) for g, f in FILES.items()))
    targets = report["targets"] = dict(zip(FILES, results))
    for name, item in targets.items():
        if "status" not in item["live"]:
            item["count_probe"] = {"skipped": "contract connection failed"}
        else:
            item["count_probe"] = await read(f"api/{name}/$count", count_shape)
    report["complete"] = ("listed" in report["index"] and
        all(g in report["metadata"].get("entity_sets", {}) and t["changed_fields"] is not None
            and "shape" in t["count_probe"] for g, t in targets.items()))
    return report


async def main():
    async with httpx.AsyncClient(base_url=CAMSTAR_BASE_URL.rstrip("/") + "/", headers=get_headers(),
                                 timeout=12, trust_env=CAMSTAR_TRUST_ENV, verify=False) as client:
        report = await audit(client)
    path = ROOT / "docs/modeling-p0-evidence.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(path.name, "complete" if report["complete"] else "incomplete")
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
