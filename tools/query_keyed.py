"""Approved Query PUT. The caller cannot supply an arbitrary payload or URL."""
import json
import os
from pathlib import Path
import re
import ssl
import time

import httpx

from config import CAMSTAR_QUERY_BASE_URL, CAMSTAR_TIMEOUT, CAMSTAR_USERNAME
from core.http_client import get_headers
from tools.catalog_approved import digest, require, unique

BASE = CAMSTAR_QUERY_BASE_URL.rstrip("/")
# Offline descriptions are never used as approval for a changed live contract.
REVIEWED = json.loads((Path(__file__).resolve().parents[1] / "core/query_put_contracts.json").read_bytes())


def contract(doc, service):
    path = "/api/" + service + "/{key}"
    op = doc["paths"][path]["put"]
    params = op["parameters"]
    require(len(params) == 1 and params[0]["name"] == "key" and params[0]["in"] == "path"
            and params[0]["required"] is True and params[0]["schema"]["type"] == "string")
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    require(ref == "#/components/schemas/" + service and "200" in op["responses"])
    schemas = doc["components"]["schemas"]
    return digest([op, schemas]), schemas[service]


def approved(token, service, key, stamp, schema):
    folder = Path(os.environ["CAMSTAR_APPROVED_REQUEST_DIR"])
    require(folder.is_absolute() and re.fullmatch("[a-f0-9]{64}", token))
    path = folder / (token + ".json")
    require(not path.is_symlink() and path.stat().st_size <= 1048576)
    cfg = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(digest(cfg) == token and set(cfg) == {
        "ticket", "expires", "base_url", "username", "route", "key", "contract", "body"})
    require(cfg["base_url"] == BASE and cfg["username"] == CAMSTAR_USERNAME and CAMSTAR_USERNAME
            and cfg["route"] == f"PUT /api/{service}/{{key}}" and cfg["key"] == key
            and cfg["contract"] == stamp and type(cfg["expires"]) is int
            and 0 < cfg["expires"] - time.time() <= 86400)
    require(isinstance(cfg["ticket"], str) and cfg["ticket"].strip())
    body = cfg["body"]
    require(isinstance(body, dict) and body and set(schema.get("required", [])) <= body.keys())
    for field, value in body.items():
        prop = schema["properties"][field]
        require(not prop.get("readOnly") and not field.lower().startswith(("cio", "__")))
        if field.lower() == "instanceid":
            require(value == key)
    receipt = folder / (digest(cfg["ticket"]) + ".used")
    require(not receipt.exists())
    return body, receipt


async def submit(service, key, token, confirm):
    result = {"submission_state": "not_submitted"}
    try:
        require(re.fullmatch(r"[A-Za-z_]\w{0,95}", service, re.ASCII)
                and service.casefold() not in {"adhoc", "advancedquery"}
                and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key))
        require(service in REVIEWED)
        if token == "describe" and not confirm:
            return dict(result, contract=REVIEWED[service], source="snapshot",
                        route=f"PUT /api/{service}/{{key}}", live_verified=False)
        require(BASE.startswith("https://") and not httpx.URL(BASE).userinfo)
        tls = ssl.create_default_context(cafile=os.getenv("CAMSTAR_CONNECTION_CA_FILE") or None)
        async with httpx.AsyncClient(verify=tls, timeout=CAMSTAR_TIMEOUT, trust_env=False,
                                     follow_redirects=False) as client:
            headers = get_headers()
            require(headers.get("Authorization"))
            r = await client.get(f"{BASE}/swagger/{service}/swagger.json", headers=headers)
            require(r.status_code == 200 and not client.cookies)
            stamp, schema = contract(r.json(), service)
            result["contract"] = stamp
            require(stamp == REVIEWED[service])
            body, receipt = approved(token, service, key, stamp, schema)
            if confirm is not True:
                return dict(result, approved=True)
            with receipt.open("x", encoding="ascii") as f:
                f.write(token)
            result.update(submission_state="unknown", readback_required=True, retry=False)
            response = await client.put(f"{BASE}/api/{service}/{key}", headers=headers, json=body)
            result["http_status"] = response.status_code
            if response.status_code == 200:
                result["submission_state"] = "http_200_unverified"
    except httpx.ConnectError as exc:
        result["error"] = ("Query TLS 证书校验失败，请核实部署信任链。" if "CERTIFICATE_VERIFY_FAILED" in str(exc)
                           else "Query 连接失败，请核实提交状态。")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, httpx.HTTPError, OverflowError, RecursionError):
        result["error"] = "审批、契约或传输检查失败。已提交或结果未知时请先核实，禁止重发。"
    return result
