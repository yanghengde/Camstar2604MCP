"""Single direct package membership change for a verified child or calendar."""
import httpx

from tools import catalog_context_events as ctx, catalog_maintenance_put as put
from tools import catalog_maintenance_scope as scope, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link


def check(group, op, root, schemas):
    key, = [p for p in op.get('parameters',[]) if p.get('in')=='path' or p.get('required')]
    props = root['properties']
    remove = props[put.REMOVE]
    if (root != schemas[group] or '200' not in op['responses'] or key['name']!='key'
            or key['in']!='path' or key.get('required') is not True or key['schema']['type']!='string'
            or remove.get('readOnly') or remove['type']!='array' or remove['items'].get('readOnly')
            or remove['items']['$ref']!='#/components/schemas/NamedObjectRef'
            or props['dataVersion']['format']!='int32'
            or set(root.get('required',[])) & {put.ASSIGN,put.REMOVE,'dataVersion'}):
        raise ValueError
    ctx.validate_model(group,True,schemas,dict(comments='string',dataVersion='integer',
                                               changePackageToAssign='NamedObjectRef'))
    ctx.validate_fields(schemas['NamedObjectRef'],dict(name='string',instanceId='string'))


def prepare(group, child, args, root, schemas):
    if set(args) != {'context','instance_id','expected_name','fields'}:
        raise ValueError
    load = dict(event_name='Load',context=args['context'],instance_id=args['instance_id'])
    data = ctx.prepare(child, True, load)
    parent = load['context']['assigned_employee' if child==ctx.DELEGATION else 'parent']
    if parent['name']!=args['expected_name']:
        raise ValueError
    if group!=child:
        ref = data['objectToChange']
        ref['cdoTypeName'] = ctx.TABLES[child][0]
        data = dict(parentDataObject=ref['parent'],objectToChange=ref)
    fields = args['fields']
    if not isinstance(fields,dict) or not put.text(fields.get('comments')):
        raise ValueError
    version = fields.get('dataVersion',0)
    if type(version) is not int or not 0<=version<=2147483647:
        raise ValueError
    action, = fields.keys()-{'comments','dataVersion'}
    package = put.package_ref(action,fields[action])
    body = {**data,**fields}
    if native.normalize_modeling_payload(group,body,root,schemas,strict=True,allow_object_to_change=True)!=body:
        raise ValueError
    return load, data, action, package, body


async def snapshot(child, load, package, member):
    if not put.CAMSTAR_QUERY_BASE_URL.lower().startswith('https://'):
        raise ValueError
    record = await ctx.snapshot(child,load)
    key = load['instance_id']
    parent = load['context']['assigned_employee' if child==ctx.DELEGATION else 'parent']
    row = await ctx.ReadContext(1).get(parent['entity'],parent['instance_id'],
                                      params={'$select':'InstanceID,Name,IsFrozen,InstanceLocked'})
    if (_has_next_link(row) or row['InstanceID']!=parent['instance_id'] or row['Name']!=parent['name']
            or row['IsFrozen'] is not False or row['InstanceLocked'] is not False):
        raise ValueError
    if child!=ctx.CALENDAR and str(record['IsFrozen']).lower() not in ('0','false'):
        raise ValueError
    return record, await put.membership(key, package, member)


async def handle(group, child, fmt, args, preview, schema_name):
    out = dict(entity=group, native_scope='package',submission_state='not_submitted',effect_verified=False)
    stage = 'contract'
    try:
        svc = native.MaintenanceService(group,'','item')
        method, template = native._route(svc,'update','1'*16,fmt)
        async with scope.channel(group, not preview or args is not None):
            op,root,schemas = await native._contract(svc,method,template)
            check(group,op,root,schemas)
            if preview:
                out.update(method=method,path=template,parameters=op['parameters'],verified_tls_required=True,
                           schema=schemas[schema_name] if schema_name else root,write_enabled=True,
                           context_fields=ctx.describe(child,True)['context_fields'],object_changes_enabled=False,
                           allowed_actions=[put.ASSIGN,put.REMOVE],preflight_supported=not schema_name,
                           preflight_fields=['instance_id','expected_name','fields','context'],
                           support_note='expected_name 为父对象或受派员工名。需 comments 与单个变更包引用。')
                if group!=child:
                    out.update(concrete_entity_required=True,concrete_entity=child)
                if args is None:
                    return raw_json(out)
            stage = 'payload'
            load,data,action,package,body = prepare(group,child,args,root,schemas)
            stage = 'before'
            before = await snapshot(child,load,package,int(action==put.REMOVE))
            if preview:
                out['preflight'] = dict(status='checks_passed',submission_state='not_submitted',write_permission='unverified')
                return raw_json(out)
            stage = 'recheck'
            if before!=await snapshot(child,load,package,int(action==put.REMOVE)):
                raise ValueError
            key = load['instance_id']
            path = template.replace('{key}',f"'{key}'" if fmt=='odata' else key)
            stage = 'submission'
            out.update(action=action,submission_state='unknown',request_evidence={},readback_required=True)
            reply = await native.request(method,path,body=body,response_formatter=raw_json,
                                         request_evidence=out['request_evidence'])
            if (out['request_evidence'].get('http_status',200)!=200
                    or not native._acknowledged(reply,method,strict=True)):
                raise ValueError
            stage = 'echo'
            ctx.echo(reply,data)
            stage = 'readback'
            after = await snapshot(child,load,package,int(action==put.ASSIGN))
            if before[0]!=after[0] or before[1][:-1]!=after[1][:-1]:
                raise ValueError
            out.update(submission_state='acknowledged',effect_verified=True,readback_required=False)
    except (*put.events.ERRORS,OverflowError,httpx.HTTPError) as exc:
        if out['submission_state']=='unknown':
            out.update(stage=stage,warning='未核实目标及包成员关系，禁止自动重发。')
        elif isinstance(exc,(scope.ChannelError,native.CertificateRejected)):
            return raw_json(scope.channel_failure(preview=preview,certificate=isinstance(exc,native.CertificateRejected)))
        else:
            out.update(stage=stage,write_enabled=False,error='核对上下文、锁定状态、目标及包成员关系。')
            if preview and args is not None:
                out['preflight'] = dict(status='blocked',stage=stage,submission_state='not_submitted')
    return raw_json(out)
