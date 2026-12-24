"""Approved Shopfloor keyed PUT. The caller cannot supply an arbitrary payload or URL."""
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import time

import httpx

from config import CAMSTAR_SHOPFLOOR_BASE_URL, CAMSTAR_TIMEOUT, CAMSTAR_USERNAME
from core.http_client import get_headers
from tools.catalog_approved import digest, require, unique

BASE = CAMSTAR_SHOPFLOOR_BASE_URL.rstrip("/")
# Offline snapshots never authorize a changed live contract or abstract service.
REVIEWED = json.loads((Path(__file__).resolve().parents[1] / "core/shopfloor_put_approved.json").read_bytes())
ROOT_REVIEWED = json.loads((Path(__file__).resolve().parents[1] / "core/shopfloor_root_approved.json").read_bytes())


def contract(doc, service):
    path = "/api/" + service + "/{key}"
    op = doc["paths"][path]["put"]
    params = op["parameters"]
    require(len(params) == 1 and params[0]["name"] == "key" and params[0]["in"] == "path"
            and params[0]["required"] is True and params[0]["schema"]["type"] == "string")
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    require(ref == "#/components/schemas/" + service and "200" in op["responses"])
    schemas = doc["components"]["schemas"]
    root = schemas[service]
    require(root["properties"]["instanceID"].get("readOnly") is True)
    return schemas


def approved(token, service, key, stamp, schemas):
    from tools.electronics_transactions import reject_secrets
    from tools.shopfloor_request import check_draft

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
    require(isinstance(cfg["ticket"], str) and cfg["ticket"].strip() and cfg["ticket"] == cfg["ticket"].strip())
    body = cfg["body"]
    require(isinstance(body, dict) and bool(body))
    reject_secrets(body)
    for field in body:
        require(field.casefold() != "instanceid" and not field.lower().startswith(("cio", "__")))
    check_draft(service, body, schemas, keyed_put=True)
    receipt = folder / (digest(cfg["ticket"]) + ".used")
    require(not receipt.exists())
    return body, receipt


async def submit(service, instance_id, token, confirm):
    result = {"submission_state": "not_submitted"}
    try:
        require(isinstance(service, str) and re.fullmatch(r"[A-Za-z_]\w{0,95}", service, re.ASCII)
                and service in REVIEWED)
        require(isinstance(instance_id, str) and re.fullmatch(r"[0-9A-Fa-f]{16}", instance_id)
                and instance_id != "0" * 16)
        entry = REVIEWED[service]
        if token == "describe" and not confirm:
            return dict(result, service=service, batch=entry["batch"], cdo_id=entry["cdo_id"],
                        contract=entry["sha256"], source="snapshot",
                        route=f"PUT /api/{service}/{{key}}",
                        request_required=entry["request_required"],
                        response_only_required=entry["response_only_required"],
                        live_verified=False, write_enabled=False, retry=False)
        require(BASE.startswith("https://") and not httpx.URL(BASE).userinfo)
        tls = ssl.create_default_context(cafile=os.getenv("CAMSTAR_CONNECTION_CA_FILE") or None)
        async with httpx.AsyncClient(verify=tls, timeout=CAMSTAR_TIMEOUT, trust_env=False,
                                     follow_redirects=False) as client:
            headers = get_headers()
            require(headers.get("Authorization"))
            r = await client.get(f"{BASE}/swagger/{service}/swagger.json", headers=headers)
            require(r.status_code == 200 and not client.cookies)
            stamp = hashlib.sha256(r.content).hexdigest()
            result["contract"] = stamp
            require(stamp == entry["sha256"])
            schemas = contract(r.json(), service)
            body, receipt = approved(token, service, instance_id, stamp, schemas)
            if confirm is not True:
                return dict(result, approved=True, service=service, instance_id=instance_id,
                            route=f"PUT /api/{service}/{instance_id}", retry=False)
            with receipt.open("x", encoding="ascii") as f:
                f.write(token)
            result.update(submission_state="unknown", readback_required=True, retry=False,
                          service=service, instance_id=instance_id,
                          route=f"PUT /api/{service}/{instance_id}")
            response = await client.put(f"{BASE}/api/{service}/{instance_id}", headers=headers, json=body)
            result["http_status"] = response.status_code
            if response.status_code == 200 and not client.cookies:
                result["submission_state"] = "http_200_unverified"
    except httpx.ConnectError as exc:
        result["error"] = ("Shopfloor TLS 证书校验失败，请核实部署信任链。" if "CERTIFICATE_VERIFY_FAILED" in str(exc)
                           else "Shopfloor 连接失败，请核实提交状态，禁止重发或改走根 POST。")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, httpx.HTTPError, OverflowError, RecursionError):
        result["error"] = "审批、契约、正文或传输检查失败。已提交或结果未知时请先核实，禁止重发或切换根 POST。"
    return result


def root_contract(doc, service):
    path = "/api/" + service
    op = doc["paths"][path]["post"]
    require(not [p for p in op.get("parameters", []) if p.get("in") == "path" or p.get("required")])
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    require(ref == "#/components/schemas/" + service and "200" in op["responses"])
    schemas = doc["components"]["schemas"]
    root = schemas[service]
    require(root["properties"]["instanceID"].get("readOnly") is True)
    return schemas


def approved_root(token, service, stamp, schemas):
    from tools.electronics_transactions import reject_secrets
    from tools.shopfloor_request import check_draft

    folder = Path(os.environ["CAMSTAR_APPROVED_REQUEST_DIR"])
    require(folder.is_absolute() and re.fullmatch("[a-f0-9]{64}", token))
    path = folder / (token + ".json")
    require(not path.is_symlink() and path.stat().st_size <= 1048576)
    cfg = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(digest(cfg) == token and set(cfg) == {
        "ticket", "expires", "base_url", "username", "route", "contract", "body"})
    require(cfg["base_url"] == BASE and cfg["username"] == CAMSTAR_USERNAME and CAMSTAR_USERNAME
            and cfg["route"] == f"POST /api/{service}"
            and cfg["contract"] == stamp and type(cfg["expires"]) is int
            and 0 < cfg["expires"] - time.time() <= 86400)
    require(isinstance(cfg["ticket"], str) and cfg["ticket"].strip() and cfg["ticket"] == cfg["ticket"].strip())
    body = cfg["body"]
    require(isinstance(body, dict) and bool(body))
    reject_secrets(body)
    for field in body:
        require(field.casefold() != "instanceid" and not field.lower().startswith(("cio", "__")))
    check_draft(service, body, schemas, keyed_put=True)
    receipt = folder / (digest(cfg["ticket"]) + ".used")
    require(not receipt.exists())
    return body, receipt


async def submit_root(service, token, confirm):
    result = {"submission_state": "not_submitted"}
    try:
        require(isinstance(service, str) and re.fullmatch(r"[A-Za-z_]\w{0,95}", service, re.ASCII)
                and service in ROOT_REVIEWED)
        entry = ROOT_REVIEWED[service]
        if token == "describe" and not confirm:
            return dict(result, service=service, cdo_id=entry["cdo_id"],
                        contract=entry["sha256"], source="snapshot",
                        route=f"POST /api/{service}",
                        request_required=entry["request_required"],
                        response_only_required=entry["response_only_required"],
                        limitation=entry["limitation"],
                        live_verified=False, write_enabled=False, retry=False)
        require(BASE.startswith("https://") and not httpx.URL(BASE).userinfo)
        tls = ssl.create_default_context(cafile=os.getenv("CAMSTAR_CONNECTION_CA_FILE") or None)
        async with httpx.AsyncClient(verify=tls, timeout=CAMSTAR_TIMEOUT, trust_env=False,
                                     follow_redirects=False) as client:
            headers = get_headers()
            require(headers.get("Authorization"))
            r = await client.get(f"{BASE}/swagger/{service}/swagger.json", headers=headers)
            require(r.status_code == 200 and not client.cookies)
            stamp = hashlib.sha256(r.content).hexdigest()
            result["contract"] = stamp
            require(stamp == entry["sha256"])
            schemas = root_contract(r.json(), service)
            body, receipt = approved_root(token, service, stamp, schemas)
            if confirm is not True:
                return dict(result, approved=True, service=service,
                            route=f"POST /api/{service}", retry=False)
            with receipt.open("x", encoding="ascii") as f:
                f.write(token)
            result.update(submission_state="unknown", readback_required=True, retry=False,
                          service=service, route=f"POST /api/{service}")
            response = await client.post(f"{BASE}/api/{service}", headers=headers, json=body)
            result["http_status"] = response.status_code
            if response.status_code == 200 and not client.cookies:
                result["submission_state"] = "http_200_unverified"
    except httpx.ConnectError as exc:
        result["error"] = ("Shopfloor TLS 证书校验失败，请核实部署信任链。" if "CERTIFICATE_VERIFY_FAILED" in str(exc)
                           else "Shopfloor 连接失败，请核实提交状态，禁止重发。")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, httpx.HTTPError, OverflowError, RecursionError):
        result["error"] = "审批、契约、正文或传输检查失败。已提交或结果未知时请先核实，禁止重发。"
    return result
