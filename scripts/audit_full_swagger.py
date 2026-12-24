"""Refresh public directories and contracts absent from the checked-in route inventories."""
import asyncio
import csv
import json
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config
from scripts import audit_shopfloor_swagger as shop

CACHE = ROOT / "tmp/full-swagger"
DOCS = ROOT / "docs"
URLS = dict(Modeling=config.CAMSTAR_BASE_URL, Shopfloor=config.CAMSTAR_SHOPFLOOR_BASE_URL,
            Query=config.CAMSTAR_QUERY_BASE_URL)


def rows(name):
    with (DOCS / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def snapshots():
    es = json.loads((DOCS/"es-03-contract.json").read_bytes())
    return {
        "Modeling": {r["分组"] for r in rows("modeling-p3-groups")} |
                    {r["group"] for i in (1, 2) for r in rows(f"es-0{i}-routes")},
        "Shopfloor": {r["分组"] for r in rows("shopfloor-operations-review")} | set(es["digests"]),
        "Query": set(),
    }


async def collect(resume=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    limit = asyncio.Semaphore(4)
    known = snapshots()

    async def area(name, url):
        async with httpx.AsyncClient(base_url=url.rstrip("/")+"/", verify=False,
                                     trust_env=config.CAMSTAR_TRUST_ENV, timeout=180) as client:
            index = await client.get("swagger/index.html")
            index.raise_for_status()
            config_text = re.search(r"var configObject = JSON.parse\('(.*?)'\);", index.text)[1]
            groups = [x["name"] for x in json.loads(config_text)["urls"]]
            if not groups or len(groups) != len(set(groups)) or not all(
                    re.fullmatch(r"[A-Za-z_]\w*", g) for g in groups):
                raise ValueError(name)
            (CACHE/f"{name}.json").write_text(json.dumps(groups))
            reviewed = set()
            if name == "Shopfloor":
                reviewed = set(json.loads((ROOT/"core/shopfloor_selection_supplement.json").read_bytes()))
                reviewed.update(json.loads((DOCS/'swagger-supplement.json').read_bytes())['Shopfloor'])
            missing = sorted((set(groups) - known[name]) | reviewed)
            print(name, len(groups), len(missing), flush=True)

            async def fetch(g):
                dest = CACHE/f"{name}-{g}.json"
                if resume and dest.exists():
                    return
                async with limit:
                    r = await client.get(f"swagger/{g}/swagger.json")
                    r.raise_for_status()
                    shop.parse(r.content)
                    dest.write_bytes(r.content)
            await asyncio.gather(*(fetch(g) for g in missing))

    await asyncio.gather(*(area(k, v) for k, v in URLS.items()))


def normalized(operations):
    result = {}
    for method, path, model in operations:
        key = method + " " + path.replace("({key})", "/{key}")
        if result.setdefault(key, model) != model:
            raise ValueError(f"Conflicting request models for {key}")
    return result


def inventory():
    """Persist route data, never full server schemas or authentication details."""
    from tools.query_keyed import contract, REVIEWED
    from tools.catalog_reads import SUPPLEMENT_FORMS
    from tools import catalog_events as events, modeling_maintenance as native
    reviewed_events = {v[0]:k for k,v in events.extra.SUPPLEMENT_EVENTS.items()}
    known = snapshots()
    records = {}
    for area in URLS:
        groups = set(json.loads((CACHE/f"{area}.json").read_bytes()))
        if known[area] - groups:
            raise ValueError(f"{area} groups removed: {known[area]-groups}")
        records[area] = {}
        for g in sorted(groups):
            path = CACHE/f"{area}-{g}.json"
            if not path.exists() and g in known[area]:
                continue
            raw = path.read_bytes()
            record = shop.parse(raw)
            if not record["operations"]:
                raise ValueError(g)
            if area == "Query" and any(m == "PUT" for m, _, _ in record["operations"]):
                stamp, _ = contract(json.loads(raw), g)
                if REVIEWED.get(g) != stamp:
                    raise ValueError("Query PUT drift: " + g)
            if area == "Modeling" and g in SUPPLEMENT_FORMS:
                doc = json.loads(raw)
                op = doc["paths"][f"/api/{g}/RequestSelectionValues"]["post"]
                model = op["requestBody"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
                schema = doc["components"]["schemas"][model]
                ref = schema["properties"]["objectToChange"]["$ref"].split("/")[-1]
                if ([ref, schema.get("required", []), model] != SUPPLEMENT_FORMS[g]
                        or not any(p["name"] == "selectionValuesExpression" and p["in"] == "query"
                                   for p in op["parameters"])):
                    raise ValueError("Modeling selection drift: " + g)
            if area == "Modeling" and g in reviewed_events:
                svc = events.service(reviewed_events[g])
                schemas = doc["components"]["schemas"]
                for operation in native.EVENT_OPERATIONS:
                    for keyed in (False, True):
                        method, path = native._route(svc, operation, "1"*16 if keyed else None, "path")
                        op = dict(doc["paths"][path]["post"], declared_context_events=native.context_events(doc))
                        root = native.request_body_schema(op, schemas, method, path)
                        events.check(svc, operation, keyed, op, root, schemas)
            records[area][g] = record
    with (DOCS/"swagger-supplement.json").open("w", encoding="utf8", newline="") as stream:
        json.dump(records, stream, ensure_ascii=False, sort_keys=True, indent=1)
        stream.write("\n")


def query_route(g, op):
    root = "/api/" + g
    if g == "AdvancedQuery" and op == "POST /api/AdvancedQuery/{key}":
        return "execute_user_query execute_advanced_query"
    if g == "AdHoc" and op == "POST /api/AdHoc":
        return "execute_adhoc_query"
    if g not in ("AdHoc", "AdvancedQuery"):
        return {"POST "+root: "execute_query_inquiry",
                "POST "+root+"/RequestSelectionValues": "request_query_selection_values",
                "PUT "+root+"/{key}": "update_query_inquiry"}.get(op, "")
    return ""


async def audit():
    from collections import Counter
    from agent.llm_client import register_tools
    from core.tool_catalog import TOOL_POLICIES, DISABLED_MODELING_PATCH_TOOLS
    from scripts import audit_modeling_p3 as model, validate_modeling_p5_36
    from tools import catalog_approved, electronics_transactions, catalog_reads, query_keyed
    from tools.shopfloor_transactions import SELECTION_SUPPLEMENT
    from core.electronics_services import EXECUTABLE, INVENTORY_FIELDS, OPERATIONS_FIELDS
    from tools.catalog_maintenance_scope import SUPPLEMENT_EVENTS
    events_by_service = {v[0]:k for k,v in SUPPLEMENT_EVENTS.items()}
    if len(events_by_service) != len(SUPPLEMENT_EVENTS):
        raise ValueError("Duplicate maintenance service")
    from tools import catalog_supplement_writes as basic

    registered = await register_tools()
    mapper = model.Mapper(registered)
    registry = {t["function"]["name"]: t["function"]["parameters"] for t in registered}
    if len(registry) != len(registered):
        raise ValueError("Duplicate MCP registration")
    validate_modeling_p5_36.reconcile(mapper)
    live = json.loads((DOCS/"swagger-supplement.json").read_bytes())
    if not query_keyed.REVIEWED.keys() <= live["Query"].keys():
        raise ValueError("Missing reviewed Query contracts")
    if not catalog_reads.SUPPLEMENT_FORMS.keys() <= live["Modeling"].keys():
        raise ValueError("Missing reviewed Modeling contracts")
    report = {}
    baseline = {}

    def add(area, g, op, status, tools="", note="", source="快照"):
        key = area, g, op
        if key in report:
            raise ValueError(key)
        names = tools.split()
        if any(n not in registry for n in names):
            raise ValueError((key, names))
        if set(names).intersection(DISABLED_MODELING_PATCH_TOOLS):
            status = "受限"
        if not names and status in ("已映射", "审批适配"):
            raise ValueError(key)
        hidden = " ".join(n for n in names if not TOOL_POLICIES[n].default_visible)
        report[key] = [status, tools, note, hidden, source]

    for r in rows("modeling-p5-6-coverage"):
        g, op, action = r["分组"], r["归一化操作"], r["动作"]
        status, names, note = mapper.match(g, op, action)
        if status in model.ENTRY:
            status = "已映射"
        elif (g, action, "{key}" in op) in catalog_approved.ROUTES:
            status, names, note = "审批适配", catalog_approved.TOOLS[action], "approved_request"
        add("Modeling", g, op, status, names, note)

    from tools import catalog_service_routes as svc_routes, catalog_maintenance_scope as maint_scope
    for i in (1, 2):
        for r in rows(f"es-0{i}-routes"):
            g, name = r["group"], r["tool"]
            op_key = r["method"] + " " + r["path"]
            op_name = r["operation"]
            keyed = r["keyed"] == "1"
            status = "仅契约" if name == "get_catalog_contract" else "已映射"
            note = op_name
            if status == "仅契约":
                if g in svc_routes.NAMED and (selected := svc_routes.mode(g, op_name, keyed)):
                    name = "update_catalog_maintenance" if op_name == "update" else "perform_catalog_maintenance_event"
                    if (not mapper.accepts(name, g) or not mapper.accepts(name, selected, "native_scope")
                            or not TOOL_POLICIES[name].always_confirm):
                        raise ValueError((g, name, selected))
                    status = "已映射"
                    note = (f"entity={g},native_scope=package，仅单包关联或移除" if selected == "package"
                            else f"entity={g},native_scope={selected},advanced={op_name=='advanced_event'},event_name={'Load' if keyed else 'New'}")
                elif g in maint_scope.BASES and op_name in ("perform_event", "advanced_event", "update"):
                    name = "update_catalog_maintenance" if op_name == "update" else "perform_catalog_maintenance_event"
                    if not mapper.accepts(name, g) or not TOOL_POLICIES[name].always_confirm:
                        raise ValueError((g, name))
                    status = "已映射"
                    note = (f"entity={g}，显式 concrete_entity，仅单个变更包操作" if op_name == "update"
                            else (f"entity={g}，显式 concrete_entity，Load,advanced={op_name=='advanced_event'}" if keyed
                                  else f"entity={g},advanced={op_name=='advanced_event'}，仅基类空表单 New"))
                elif (g, op_name, keyed) in catalog_approved.EXTRA_ROUTES:
                    name = catalog_approved.TOOLS[op_name]
                    if (catalog_approved.EXTRA_ROUTES[g, op_name, keyed] != (r["method"], r["path"])
                            or not mapper.accepts(name, g) or not TOOL_POLICIES[name].always_confirm):
                        raise ValueError((g, name, op_name))
                    status = "审批适配"
                    note = ("部署端单次审批，显式具体子类 observer，核对现行 ROR 源、目标新版本不存在、Description 及 IsRevOfRcd=false"
                            if op_name == "revise" else "部署端单次审批，显式具体子类 observer，核对身份及 Description，删除须再核对 404")
                elif g in catalog_reads.ES_READ_BASES and op_name in ("list", "get", "count"):
                    name = model.CATALOG[op_name]
                    if not mapper.accepts(name, g):
                        raise ValueError((g, name, op_name))
                    status = "已映射"
                    note = f"entity={g}，须指定 concrete_entity（基类 Name 不持久化 2424886，返回子类指引）"
            elif not any(mapper.accepts(name, r[k]) for k in ("entity", "group")):
                raise ValueError((g, name))
            add("Modeling", g, op_key, status, name, note)

    for r in rows("shopfloor-operations-review"):
        g = r["分组"]
        record = baseline.setdefault(g, dict(sha256=r["Swagger SHA256"], operations=[]))
        for path in r["原始路径"].split():
            record["operations"].append([r["归一化操作"].split()[0], path, r["请求模型"]])
    for g, kind, op, _, names, note, *_ in shop.report(baseline, registry):
        add("Shopfloor", g, op, "已映射" if names else "未映射", names, kind+" "+note)

    es = electronics_transactions.catalog()
    for r in rows("es-03-routes"):
        g = r["服务"]
        if g not in es["digests"]:
            continue
        path = r["路径"]
        names, status = "", "未映射"
        if path == "/api/"+g and r["方法"] == "POST":
            names, status = "get_shopfloor_transaction_context", "仅草稿"
            if g in EXECUTABLE:
                names, status = "prepare_electronics_transaction execute_production_station_transition", "已映射"
        elif path.endswith("/RequestSelectionValues") and g in es["selections"]:
            names, status = "get_shopfloor_transaction_context", "已映射"
        add("Shopfloor", g, r["方法"]+" "+path, status, names, r["业务"])

    supplement = electronics_transactions.supplement()
    from tools.shopfloor_events import INDEX, ROUTES
    if not (supplement["digests"].keys() | (SELECTION_SUPPLEMENT.keys() - INDEX.keys())) <= live["Shopfloor"].keys():
        raise ValueError("Missing reviewed Shopfloor contracts")
    for area, records in live.items():
        for g, record in records.items():
            ops = normalized(record["operations"])
            previous = {k[2] for k in report if k[:2] == (area, g)}
            if previous:
                if previous != ops.keys():
                    raise ValueError((area, g, previous ^ ops.keys()))
                extra = SELECTION_SUPPLEMENT.get(g, {}) if area == "Shopfloor" else {}
                if extra and extra["sha256"] != record["sha256"]:
                    raise ValueError("Shopfloor candidate drift: " + g)
                for op in ops:
                    row = report[area, g, op]
                    row[-1] = "现场路径"
                    if op.endswith("/RequestSelectionValues") and extra.get("selection"):
                        if row[1]:
                            raise ValueError("Duplicate selection: " + g)
                        row[:3] = ["已映射", "get_shopfloor_transaction_context",
                                   extra["selection"][0]+", include_candidates=true"]
                continue
            for op in ops:
                method, path = op.split()
                status, names, note = "未映射", "", ""
                if area == "Query":
                    names = query_route(g, op)
                    if method == "PUT" and g not in query_keyed.REVIEWED:
                        names = ""
                    if names:
                        status = "审批适配" if method == "PUT" else "已映射"
                elif area == "Modeling":
                    action = model.action_of(g, method, path)
                    if g == "MfgLines":
                        names = dict(get="get_mfgline", list="list_mfglines", delete="delete_mfgline",
                                     create="create_mfgline", update="update_mfgline", count="get_mfglines_count",
                                     selection_values="request_mfgline_selection_values").get(action, "")
                    elif g in svc_routes.NAMED and action in ("event", "advanced", "native_update"):
                        op_kind = {"event": "perform_event", "advanced": "advanced_event", "native_update": "update"}[action]
                        selected = svc_routes.mode(g, op_kind, "{key}" in path)
                        names = "update_catalog_maintenance" if op_kind == "update" else "perform_catalog_maintenance_event"
                        if (not selected or not mapper.accepts(names, g)
                                or not mapper.accepts(names, selected, "native_scope")
                                or not TOOL_POLICIES[names].always_confirm):
                            raise ValueError((g, names, selected))
                        note = (f"entity={g},native_scope=package，仅单包关联或移除" if selected == "package"
                                else f"entity={g},native_scope={selected},advanced={action=='advanced'},event_name={'Load' if '{key}' in path else 'New'}")
                    elif g in events_by_service and method == 'PUT' and path == f'/api/{g}/{{key}}':
                        names = 'update_catalog_maintenance'
                        entity = events_by_service[g]
                        if not mapper.accepts(names, entity) or not TOOL_POLICIES[names].always_confirm:
                            raise ValueError((g, names))
                        note = f'entity={entity}，单包分配或移除'
                    elif (g, action, '{key}' in path) in catalog_approved.EXTRA_ROUTES:
                        names = catalog_approved.TOOLS[action]
                        if (catalog_approved.EXTRA_ROUTES[g, action, '{key}' in path] != (method, path)
                                or not mapper.accepts(names, g) or not TOOL_POLICIES[names].always_confirm):
                            raise ValueError((g, names))
                        note = ('部署端单次审批，核对现行 ROR 源、目标新版本不存在、Description 及 IsRevOfRcd=false'
                                if action == 'revise' else '部署端单次审批，核对身份及 Description，删除须再核对 404')
                        status = '审批适配'
                    elif g in events_by_service and action in ("event","advanced"):
                        entity = events_by_service[g]
                        names = "perform_catalog_maintenance_event"
                        if (not mapper.accepts(names, entity) or not mapper.accepts("get_catalog_contract",entity)
                                or not TOOL_POLICIES[names].always_confirm):
                            raise ValueError((g, entity, op))
                        event = "Load" if "{key}" in op else "New"
                        note = f"entity={entity}, event_name={event}, advanced={str(action=='advanced').lower()}，不保存"
                    elif g in basic.ENTITIES and action in ("create", "update"):
                        names = model.CATALOG[action]
                        if (not mapper.accepts(names, g) or not TOOL_POLICIES[names].always_confirm
                                or mapper.catalog._route(g, action) != (method, path)):
                            raise ValueError((g, names, op))
                        note = "新增 name 及可选 description、notes" if action == "create" else "核对实例和名称，仅修改 description、notes"
                    elif (action == "selection_values" and g in catalog_reads.SUPPLEMENT_FORMS
                          and mapper.accepts("request_catalog_selection_values", g)):
                        names = "request_catalog_selection_values"
                        note = "ObjectToChange, maintenance=" + str(g.endswith("Maint")).lower()
                    elif action in ("list", "get", "count") and mapper.accepts(model.CATALOG[action], g):
                        names, note = model.CATALOG[action], "仅目录身份或计数"
                    if names and status != "审批适配":
                        status = "已映射"
                elif g in supplement["digests"]:
                    if supplement["digests"][g] != record["sha256"]:
                        raise ValueError("Shopfloor supplement drift: " + g)
                    if op == f"POST /api/{g}":
                        status, names = "仅草稿", "get_shopfloor_transaction_context"
                        if g in INVENTORY_FIELDS or g in OPERATIONS_FIELDS:
                            if (not mapper.accepts("prepare_electronics_transaction", g, "service")
                                    or g not in electronics_transactions.p.ELECTRONICS
                                    or "verify_production_transaction" not in registry):
                                raise ValueError(g)
                            status = "已映射"
                            names = "prepare_electronics_transaction execute_production_station_transition"
                            note = ("单容器 " + INVENTORY_FIELDS[g] if g in INVENTORY_FIELDS
                                    else OPERATIONS_FIELDS[g] + "，" + electronics_transactions.operations.LIMITS[g])
                    elif op == f"POST /api/{g}/RequestSelectionValues" and g in supplement["selections"]:
                        status, names = "已映射", "get_shopfloor_transaction_context"
                        note = supplement["selections"][g][0]+", include_candidates=true"
                add(area, g, op, status, names, note, "现场路径")

    for service in events_by_service:
        for suffix in ("PerformEvent","AdvancedPerformEvent"):
            for prefix in ("","{key}/"):
                if report["Modeling",service,f"POST /api/{service}/{prefix}{suffix}"][1] != "perform_catalog_maintenance_event":
                    raise ValueError((service, prefix, suffix))
    for g, form in INDEX.items():
        record = live['Shopfloor'].get(g) or baseline.get(g) or {'sha256': es['digests'].get(g)}
        if not record or record['sha256'] != form['sha256']:
            raise ValueError(('Unreviewed form', g))
        if form.get('selection') and g not in live['Shopfloor']:
            op = f'POST /api/{g}/RequestSelectionValues'
            row = report['Shopfloor', g, op]
            if row[1]:
                raise ValueError(('Duplicate candidate', g))
            row[:3] = ['已映射', 'get_shopfloor_transaction_context',
                       form['selection'][0] + ', include_candidates=true']
        for action in form['actions']:
            suffix, _, event, _ = ROUTES[action]
            op = f'POST /api/{g}/' + suffix
            name = 'inspect_shopfloor_form'
            row = report['Shopfloor', g, op]
            if (row[1] or not mapper.accepts(name, action, 'action')
                    or not TOOL_POLICIES[name].always_confirm):
                raise ValueError((g, op, action))
            row[:4] = ['已映射', name, f'{action}，仅 {event}，不提交主事务', name]
    from tools.shopfloor_transactions import PUT_REVIEW, put_contract, put_models
    from tools import shopfloor_keyed
    saved_put = put_models()
    file_row = report['Shopfloor', 'DocAttachmentsTxn', 'POST /api/DocAttachmentsTxn/Download']
    file_tool = 'get_quality_process_object_context'
    if (file_row[1] or 'download_attachment_id' not in registry[file_tool]['properties']
            or not mapper.accepts(file_tool, 'update_attachment', 'action')):
        raise ValueError('Attachment download dispatch conflict')
    file_row[:3] = ['已映射', file_tool, 'update_attachment，download_attachment_id 指定当前活动附件，限 256 KiB']
    if 'put_instance_id' not in registry['get_shopfloor_transaction_context']['properties']:
        raise ValueError('Missing keyed request validator')
    if PUT_REVIEW.keys() != INDEX.keys():
        raise ValueError('Shopfloor PUT coverage drift')
    if not shopfloor_keyed.REVIEWED.keys() <= PUT_REVIEW.keys():
        raise ValueError('Unknown Shopfloor approved PUT service')
    if ('update_shopfloor_instance' not in registry
            or not TOOL_POLICIES['update_shopfloor_instance'].always_confirm
            or TOOL_POLICIES['update_shopfloor_instance'].default_visible):
        raise ValueError('Shopfloor approved PUT tool policy drift')
    if not shopfloor_keyed.ROOT_REVIEWED.keys() <= PUT_REVIEW.keys():
        raise ValueError('Unknown Shopfloor approved root POST service')
    if ('execute_approved_shopfloor_transaction' not in registry
            or not TOOL_POLICIES['execute_approved_shopfloor_transaction'].always_confirm
            or TOOL_POLICIES['execute_approved_shopfloor_transaction'].default_visible):
        raise ValueError('Shopfloor approved root POST tool policy drift')
    for g, entry in shopfloor_keyed.ROOT_REVIEWED.items():
        info = put_contract(g)
        model = saved_put['overrides'][g].get(g, saved_put['models'][g])
        ro_req = [k for k in info['required'] if model['properties'][k].get('readOnly')]
        req_body = [k for k in info['required'] if k not in ro_req]
        if (info['designer_abstract'] or entry['sha256'] != info['swagger_sha256']
                or entry['cdo_id'] != info['cdo_id']
                or entry['request_required'] != req_body
                or entry['response_only_required'] != ro_req):
            raise ValueError(('Shopfloor approved root POST drift', g))
        root_row = report['Shopfloor', g, 'POST /api/' + g]
        if root_row[0] == '已映射':
            raise ValueError(('Duplicate Shopfloor root POST mapping', g))
        root_row[:4] = [
            '审批适配', 'execute_approved_shopfloor_transaction',
            f"部署端单次审批，校验现场 Swagger 摘要与正文模型，禁止重发，HTTP 200 须独立核实。{entry['limitation']}",
            'execute_approved_shopfloor_transaction',
        ]
    for g in PUT_REVIEW:
        info = put_contract(g)
        row = report['Shopfloor', g, 'PUT ' + info['path']]
        model = saved_put['overrides'][g].get(g, saved_put['models'][g])
        if (row[1] or info['model'] != g or not info['instance_id_read_only']
                or model.get('required', []) != info['required'] or not model['properties']['instanceID']['readOnly']):
            raise ValueError(('Shopfloor PUT conflict', g))
        if g in shopfloor_keyed.REVIEWED:
            entry = shopfloor_keyed.REVIEWED[g]
            ro_req = [k for k in info['required'] if model['properties'][k].get('readOnly')]
            req_body = [k for k in info['required'] if k not in ro_req]
            if (info['designer_abstract'] or entry['sha256'] != info['swagger_sha256']
                    or entry['cdo_id'] != info['cdo_id']
                    or entry['request_required'] != req_body
                    or entry['response_only_required'] != ro_req):
                raise ValueError(('Shopfloor approved PUT drift', g))
            row[:4] = [
                '审批适配', 'update_shopfloor_instance',
                f"部署端单次审批（第 {entry['batch']} 批），校验 16 位实例 ID、现场 Swagger 摘要与正文模型，禁止重发或切换根 POST，HTTP 200 须独立核实。",
                'update_shopfloor_instance',
            ]
        else:
            scope = '设计器抽象服务，' if info['designer_abstract'] else ''
            row[:3] = ['仅草稿', 'get_shopfloor_transaction_context', scope + 'put_instance_id + request_draft，' + info['limitation']]
    from scripts.swagger_limits import annotate, summary
    annotate(report, rows)
    summary(DOCS, report, live, len(registry))
    with (DOCS/"swagger-mcp-audit.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["模块","分组","归一化操作","状态","入口","范围","默认隐藏","契约来源"])
        for key, values in sorted(report.items()):
            writer.writerow([*key, *values])
    context = {r["分组"]: r for r in rows("shopfloor-p6-39")}
    with (DOCS/"swagger-shopfloor-pending.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["服务", "主事务", "状态", "已有上下文或相关入口", "限制", "契约来源"])
        for (area, g, op), (status, names, _, _, source) in sorted(report.items()):
            if area != "Shopfloor" or op != f"POST /api/{g}" or status in ("已映射", "审批适配"):
                continue
            previous = context.get(g, {})
            limit = report[area, g, op][2]
            writer.writerow([g, op, status, previous.get("业务入口") or names, limit, source])
    for area in URLS:
        keys = [k for k in report if k[0] == area]
        print(area, len({k[1] for k in keys}), len(keys), Counter(report[k][0] for k in keys))


if __name__ == "__main__":
    if "--refresh" in sys.argv:
        asyncio.run(collect("--resume" in sys.argv))
    if "--refresh" in sys.argv or "--import-cache" in sys.argv:
        inventory()
    asyncio.run(audit())

