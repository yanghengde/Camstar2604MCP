"""Single-use, deployment-reviewed Modeling requests. No caller-controlled URLs or payloads."""
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Literal

import httpx

from config import CAMSTAR_USERNAME
from tools import catalog_connections as net, catalog_reads, modeling_maintenance as native
from tools import catalog_supplement_writes as basic
from tools.catalog_maintenance_choices import unique
from tools.modeling_details import raw_json

CREATE = frozenset("Applications Bills DataTransports MaintenanceReqs NamedDataObjectEntitySubEntities ObjectGroups "
                   "ProcessLists ProcessObjectTemplates RevisionedObjectEntitySubEntities SetSessionFilterTags "
                   "SPCControls UIProviderComponents UserCodes UserCodeWithWMs".split())
UPDATE = frozenset(("DataTransports","SetSessionFilterTags","SPCControls"))
DELETE = frozenset("ExternalPermissions FilterTags MessageCategoryLabels ModelingESigReqs OperatorLogs Resources "
                   "RevisionedObjectGroups SetSessionFilterTags SPCControls UserLabels V4_SystemSecurityGroups".split())
SECURITY = frozenset("V4_InstanceSecurity V4_ObjectTypeSecurity V4_Security V4_ServiceSecurity".split())
EVENT = SECURITY | {"ProcessTimerMaint"}
PUT = EVENT | {"RolePermissionsMaint","SetSessionFilterTagMaint","WIPMsgMaint"}
Create = Literal[tuple(sorted(CREATE))]
Update = Literal[tuple(sorted(UPDATE))]
Delete = Literal[tuple(sorted(DELETE))]
Service = Literal[tuple(sorted(PUT))]
Event = Literal[tuple(sorted(EVENT))]
ROUTES = {}
for action, groups, method, suffix in (
    ("create",CREATE,"POST",""), ("update",UPDATE,"PUT","/{key}"), ("delete",DELETE,"DELETE","/{key}"),
    ("native_update",PUT,"PUT","/{key}"), ("event",EVENT,"POST","/{key}/PerformEvent"),
    ("event",SECURITY,"POST","/PerformEvent"), ("advanced",EVENT,"POST","/{key}/AdvancedPerformEvent"),
):
    for group in groups:
        ROUTES[group,action,"{key}" in suffix] = method, "/api/"+group+suffix

TOOLS = dict(create="create_catalog_item",update="update_catalog_item",delete="delete_catalog_item",
             revise="revise_catalog_item",native_update="update_catalog_maintenance",
             event="perform_catalog_maintenance_event",advanced="perform_catalog_maintenance_event")


# Only concrete entity forms with an existing catalog identity read path.
EXTRA_DELETE = frozenset('''
CIOBindings CIOBuffers CIOCamstarConnections CIOChannelAdapters
CIOChannelSources CIODataHandlers CIODataHubAdapters CIODataPointInstances
CIODataPointTypes CIODatabaseAdapters CIODispatchRules CIOFileAdapters
CIOFilters CIOFlatFileAdapters CIOFlatPosFileAdapters CIOFunctions
CIOListProcessors CIOMOMAdapters CIOMSMQAdapters CIOMessageChannels
CIOMessageMaps CIOMessageTypes CIOOutboundMsgDefs CIOPlugInAdapters
CIOSMSAdapters CIOScheduleAdapters CIOSerialPortAdapters CIOSettingses
CIOShopfloorAdapters CIOSystemDispatchRules CIOTemplates CIOWebAPIAdapters
CIOWebAPIClientAdapters CIOWebServiceAdapters CIOWorkflows ComputerGroups
Computers CustInventoryTransfers CustomerComplaints FeederBankFamilies
FeederBankGroups FeederBanks FeederFamilies FeederGroups
FeederPlans FeederSlots Feeders MaintenanceWorkOrders
Params ProductConversionPlans SupplierProfiles TDAReasons
TDAs YieldLimitsTxns cioQueryPortalPages isAutoStartSettingses
isDefectMappings isDefectReasonGroups isDefectReasons isDefectSeverities
isDeviceFamilies isDeviceGroups isDevices isInventoryLocationFamilies
isInventoryLocations isMaterialQueues isOEESettingses isRecipePlans
isRepairActionGroups isRepairActions isSettingses
'''.split())
EXTRA_WRITE = EXTRA_DELETE - basic.ENTITIES
EXTRA_REVISE = frozenset(('CIOListProcessors', 'CIOMessageMaps', 'CIOTemplates', 'CIOWorkflows', 'FeederPlans'))
ES_BASE_OBSERVERS = {
    'ES_NDOses': ('Computers', 'FeederSlots', 'Params', 'ProductConversionPlans', 'TDAReasons', 'TDAs'),
    'ES_RDOses': ('FeederPlans',),
}
ES_BASE_WRITE = frozenset(ES_BASE_OBSERVERS)
ES_BASE_REVISE = frozenset(('ES_RDOses',))
ExtraWrite = Literal[tuple(sorted(EXTRA_WRITE | ES_BASE_WRITE))]
ExtraDelete = Literal[tuple(sorted(EXTRA_DELETE | ES_BASE_WRITE))]
ExtraRevise = Literal[tuple(sorted(EXTRA_REVISE | ES_BASE_REVISE))]
EXTRA_ROUTES = {
    (g, action, action in ('update', 'delete')): (
        method, '/api/' + g + ('' if action in ('create', 'revise') else '/{key}'))
    for action, method, groups in [('create', 'POST', EXTRA_WRITE | ES_BASE_WRITE),
                                   ('update', 'PUT', EXTRA_WRITE | ES_BASE_WRITE),
                                   ('delete', 'DELETE', EXTRA_DELETE | ES_BASE_WRITE),
                                   ('revise', 'PATCH', EXTRA_REVISE | ES_BASE_REVISE)]
    for g in groups
}


def validate_extra(g, action, cfg):
    if g in ES_BASE_OBSERVERS:
        required = ['name', 'revision'] if g == 'ES_RDOses' else ['name']
        require(cfg['observer'] in ES_BASE_OBSERVERS[g] and bool(cfg['revision']) == ('revision' in required))
    else:
        _, required, _ = catalog_reads.SUPPLEMENT_FORMS[g]
        require(cfg['observer'] == g and bool(cfg['revision']) == ('revision' in required))
    require(cfg['projection'] == ['Description'])
    if action == 'revise':
        require(g in EXTRA_REVISE | ES_BASE_REVISE and 'revision' in required)
        body = cfg['body']
        require(isinstance(body, dict) and set(body) == set(required) | {'description', 'isRevOfRcd'}
                and body['isRevOfRcd'] is False and net.text(body['description'])
                and all(body[k] is not None for k in required))
    elif action != 'delete':
        body = cfg['body']
        require(isinstance(body, dict) and set(body) == set(required) | {'description'}
                and net.text(body['description']) and all(body[k] is not None for k in required))
    if g == 'CIOListProcessors' and action != 'delete':
        expr = cfg['body'].get('listExpression')
        require(isinstance(expr, str) and 0 < len(expr.strip()) <= 255 and expr == expr.strip()
                and expr.isprintable() and '\x00' not in expr
                and not re.search('password|secret|token|credential', expr, re.I))


def digest(obj):
    data=json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError


def profile(token, route):
    require(re.fullmatch('[a-f0-9]{64}',token))
    folder=Path(os.environ['CAMSTAR_APPROVED_REQUEST_DIR'])
    require(folder.is_absolute())
    path=folder/(token+'.json')
    require(not path.is_symlink() and path.stat().st_size<=1048576)
    cfg=json.loads(path.read_text(encoding='utf-8'),object_pairs_hook=unique)
    require(digest(cfg)==token and set(cfg)==set(
        'ticket expires base_url username route name key revision body contract observer projection before after evidence nonce'.split()))
    require(cfg['route']==route and cfg['base_url']==net.CAMSTAR_BASE_URL.rstrip('/')
            and cfg['username']==CAMSTAR_USERNAME and net.text(CAMSTAR_USERNAME)
            and type(cfg['expires']) is int and 0 < cfg['expires']-time.time() <= 86400)
    require(net.text(cfg['ticket']) and net.text(cfg['name']) and net.text(cfg['evidence']))
    require(re.fullmatch('[a-f0-9]{64}',cfg['nonce']))
    require(cfg['revision'] is None or net.text(cfg['revision']))
    require(all(re.fullmatch('[a-f0-9]{64}',cfg[k]) for k in ('before','after','contract')))
    # Reissuing a different manifest under the same ticket must not repeat a submission.
    receipt=folder/(digest(cfg['ticket'])+'.used')
    require(not receipt.exists())
    return cfg,receipt


def validate_path(op,action,keyed):
    params=[p for p in op.get('parameters',[]) if p['in']=='path']
    require(len(params)==int(keyed))
    for p in params:
        require(p['name']=='key' and p['schema']['type']=='string')
        # Camstar omits required on event path keys. The template and profile still require an ID.
        require(p.get('required') is True or (action in ('event','advanced') and 'required' not in p))


def validate_body(g,a,cfg,op,schemas,path):
    body=cfg['body']
    if a=='delete':
        require(body is None and 'requestBody' not in op)
        return
    require(isinstance(body,dict) and body)
    method = 'PATCH' if a == 'revise' else ('POST' if a in ('create','event','advanced') else 'PUT')
    root=native.request_body_schema(op,schemas,method,path)
    if g=='SetSessionFilterTags':
        props=root['properties']
        require(set(root['required'])=={'name'} and props['name'].get('readOnly') is True
                and props['filterTagsSession']['type']=='string' and not props['filterTagsSession'].get('readOnly'))
        require(cfg['name']==CAMSTAR_USERNAME and cfg['observer']==g and cfg['revision'] is None
                and cfg['projection']==['FilterTagsSession'] and set(body)=={'filterTagsSession'}
                and net.text(body['filterTagsSession']))
        return
    require(set(root.get('required',()))<=body.keys())
    payload=body.copy()
    if a in ('create','update','revise'):
        require(body['name']==cfg['name'] and body.get('revision')==cfg['revision'])
        if a=='revise':
            ror = root['properties'].get('isRevOfRcd', {})
            require(ror.get('type') == 'boolean' and not ror.get('readOnly') and body.get('isRevOfRcd') is False)
        if g=='ProcessLists':
            require(body['tasks']==[] and payload.pop('tasks-Expanded')==[]
                    and root['properties']['tasks-Expanded']['type']=='array' and body['executionMode'] in (1,2))
        if g=='DataTransports':
            require(net.text(body['userName']) and net.text(body['password']))
    if a=='native_update':
        if g in SECURITY:
            require(isinstance(body.get('permissions'),list) and body['permissions'])
            if g=='V4_ServiceSecurity':
                require(body.get('serviceName')==cfg['name'])
        else:
            require(body.get('objectChanges') and body.get('objectToChange'))
    if a in ('event','advanced'):
        slot,data=('firstEvent','beforeEventData') if a=='advanced' else ('event','data')
        require(set(body)<={slot,data} and body[slot]=={'eventName':'Load'})
    if a!='create':
        for key in ('instanceID','instanceId'):
            if key in body:
                require(body[key]==cfg['key'])
        ref=body.get('objectToChange')
        if ref is not None:
            require(ref['name']==cfg['name'] and ref.get('instanceId',cfg['key'])==cfg['key']
                    and ref.get('revision')==cfg['revision'])
    require(native.normalize_modeling_payload(g,payload,root,schemas,strict=True,allow_object_to_change=True)==payload)


async def observe(client,cfg,a):
    subject=cfg['observer']
    require(re.fullmatch('[A-Za-z][A-Za-z0-9_]*',subject))
    name=cfg['name'].replace("'","''")
    expr=f"Name eq '{name}'"
    if cfg['revision']:
        expr+=" and Revision eq '"+cfg['revision'].replace("'","''")+"'"
    fields=cfg['projection']
    require(isinstance(fields,list) and fields and all(re.fullmatch('[A-Za-z][A-Za-z0-9_]*',f)
            and not re.search('password|secret|token|credential',f,re.I) for f in fields))
    columns={'Name','InstanceID',*fields}
    if cfg['revision']:
        columns.add('Revision')
    if a == 'revise':
        columns.add('IsRevOfRcd')
    if a in ('delete','update') and subject!='SetSessionFilterTags':
        columns.update(('IsFrozen','InstanceLocked'))
        if cfg['revision']:
            columns.add('IsRevOfRcd')
    page=await net.read(client,'/api/'+subject,{'$filter':expr,'$top':2,'$select':','.join(sorted(columns))})
    rows=page['value']
    require(isinstance(rows,list) and len(rows)<=1)
    if rows:
        row,=rows
        require(columns<=row.keys())
        require(row['Name']==cfg['name'] and row.get('Revision')==cfg['revision'])
        ident=catalog_reads.instance(row['InstanceID'])
        if subject=='SetSessionFilterTags':
            require(not client.cookies and cfg['name']==CAMSTAR_USERNAME)
            employee=await net.read(client,'/api/Employees/'+ident,
                                    {'$select':'InstanceID,Name,CanLogin,InstanceLocked,IsFrozen'})
            require(not client.cookies and employee['InstanceID']==ident and employee['Name']==cfg['name']
                    and employee['CanLogin'] is True and employee['IsFrozen'] is False and employee['InstanceLocked'] is False)
        if cfg['key']:
            require(ident==cfg['key'])
        if a in ('delete','update') and subject!='SetSessionFilterTags':
            require(row['IsFrozen'] is False and row['InstanceLocked'] is False and row.get('IsRevOfRcd',False) is False)
        # A create or revise receives a server-generated ID. Verify it but omit it from the pre-approved projection.
        if a in ('create','revise') and subject!='SetSessionFilterTags':
            columns.remove('InstanceID')
        return [{k:row[k] for k in columns}]
    return []


async def verify_ror_source(client, cfg, *, source_key=None, source_revision=None):
    subject = cfg['observer']
    require(re.fullmatch('[A-Za-z][A-Za-z0-9_]*', subject))
    name = cfg['name'].replace("'", "''")
    page = await net.read(client, '/api/' + subject, {
        '$filter': f"Name eq '{name}' and IsRevOfRcd eq true",
        '$top': 2,
        '$select': 'InstanceID,Name,Revision,IsFrozen,InstanceLocked,IsRevOfRcd',
    })
    rows = page['value']
    require(isinstance(rows, list) and len(rows) == 1)
    row, = rows
    ident = catalog_reads.instance(row['InstanceID'])
    require(row['Name'] == cfg['name'] and row['IsRevOfRcd'] is True
            and row['IsFrozen'] is False and row['InstanceLocked'] is False
            and net.text(row['Revision']) and row['Revision'].casefold() != cfg['revision'].casefold())
    if source_key is not None or source_revision is not None:
        require(ident == source_key and row['Revision'] == source_revision)
    return row


async def handle(g,a,keyed,token,*,execute=False,key=None,name=None,revision=None,source_key=None,source_revision=None):
    out=dict(entity=g,submission_state='not_submitted',write_enabled=False)
    try:
        route_key = g, a, keyed
        method, path = (EXTRA_ROUTES if route_key in EXTRA_ROUTES else ROUTES)[route_key]
        route=method+' '+path
        out.update(method=method,path=path,tool=TOOLS[a],profile_required=True)
        async with net.client() as client:
            from core import http_client
            context=http_client._request_client.set(client)
            try:
                op,schemas=await native.read_operation_contract(g,method,path)
            finally:
                http_client._request_client.reset(context)
            require('200' in op['responses'])
            validate_path(op,a,keyed)
            stamp=digest([op,schemas])
            out.update(contract=stamp)
            if token=='describe' and not execute:
                return raw_json(out)
            cfg,receipt=profile(token,route)
            require(stamp==cfg['contract'])
            if a in ('create','update'):
                from tools.catalog_dispatch import CHILDREN
                require(cfg['observer']==g or cfg['observer'] in CHILDREN.get(g,()) or cfg['observer'] in ES_BASE_OBSERVERS.get(g,()))
            if g in ('SetSessionFilterTagMaint','SetSessionFilterTags'):
                require(cfg['name']==CAMSTAR_USERNAME and cfg['observer']=='SetSessionFilterTags')
            if g=='ProcessTimerMaint':
                require(cfg['observer']=='ProcessTimers' and net.text(cfg['revision']))
            if g=='RolePermissionsMaint':
                require(cfg['observer']=='RolePermissionses')
            if keyed:
                catalog_reads.instance(cfg['key'])
            else:
                require(cfg['key'] is None)
            if execute:
                require((key,name,revision)==(cfg['key'],cfg['name'],cfg['revision']))
            if route_key in EXTRA_ROUTES:
                validate_extra(g, a, cfg)
            validate_body(g,a,cfg,op,schemas,path)
            event=a in ('advanced','event')
            require((cfg['before']==cfg['after'])==event)
            if a=='native_update':
                require(len(set(cfg['projection'])-{'Name','InstanceID','Revision','ChangeCount'})>0)
            if a=='delete':
                require((cfg['observer']==g or cfg['observer'] in ES_BASE_OBSERVERS.get(g,())) and cfg['after']==digest([]))
            creating=a in ('create','revise') and g!='SetSessionFilterTags'
            if creating:
                require(cfg['before']==digest([]))
            source = await verify_ror_source(client, cfg, source_key=source_key, source_revision=source_revision) if a == 'revise' else None
            before=await observe(client,cfg,a)
            require(digest(before)==cfg['before'] and bool(before)==(not creating))
            out.update(ticket=cfg['ticket'],write_enabled=True)
            if not execute:
                return raw_json(out)
            if a == 'revise':
                require(await verify_ror_source(client, cfg, source_key=source_key, source_revision=source_revision) == source)
            require(await observe(client,cfg,a)==before)
            headers=net.get_headers()
            require(headers.get('Authorization') and not client.cookies)
            require(profile(token,route)==(cfg,receipt))
            url=cfg['base_url']+path.format(key=cfg['key'])
            with receipt.open('x',encoding='ascii') as f:
                f.write(token)
            out.update(submission_state='unknown',readback_required=True,write_enabled=False)
            resp=await client.request(method,url,headers=headers,**({} if a=='delete' else {'json':cfg['body']}))
            out['http_status']=resp.status_code
            require(resp.status_code==200)
            require(not client.cookies)
            if resp.content:
                reply=json.loads(resp.content,object_pairs_hook=unique)
                require(native._acknowledged(json.dumps(reply),method,strict=True))
                if event:
                    changes=reply.get('objectChanges') or reply.get('ObjectChanges') or {}
                    require(changes.get('name',changes.get('Name'))==cfg['name'])
                    if keyed:
                        require(changes.get('instanceId',changes.get('InstanceID'))==cfg['key'])
                    require(changes.get('revision',changes.get('Revision'))==cfg['revision'])
            else:
                require(not event)
            after=await observe(client,cfg,a)
            if route_key in EXTRA_ROUTES and a != 'delete':
                require(after[0]['Description'] == cfg['body']['description'])
                if a == 'revise':
                    require(after[0]['IsRevOfRcd'] is False)
            if g=='SetSessionFilterTags' and a in ('create','update'):
                require(after==[dict(before[0],FilterTagsSession=cfg['body']['filterTagsSession'])])
            require(digest(after)==cfg['after'] and bool(after)==(a!='delete'))
            if a=='delete':
                check_url = cfg['base_url'] + '/api/' + cfg['observer'] + '/' + cfg['key'] if g in ES_BASE_OBSERVERS else url
                result=await client.get(check_url,headers=headers)
                require(result.status_code==404)
            out.update(submission_state='acknowledged',readback_required=False,observation_verified=True)
    except native.CertificateRejected:
        out['write_enabled'] = False
        out['error_code'] = 'certificate_verify_failed'
        out['error'] = ('回执或回读未核实，禁止重发。' if out['submission_state'] == 'unknown'
                        else 'HTTPS 证书验证失败，未提交。请核对服务证书链并配置 CAMSTAR_CONNECTION_CA_FILE 后重试。')
    except (ValueError,KeyError,IndexError,TypeError,AttributeError,OSError,httpx.HTTPError,RuntimeError,OverflowError,RecursionError):
        out['write_enabled']=False
        out['error']='回执或回读未核实，禁止重发。' if out['submission_state']=='unknown' else '部署审批、契约或目标核对失败，未提交。'
    return raw_json(out)
