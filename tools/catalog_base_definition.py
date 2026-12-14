"""Explicit direct operations on the persistent DataCollectionDef CDO only."""
from tools import catalog_reads as reads, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import query_rows, sql_number, sql_boolean

ENTITY = 'DataCollectionDefs'
PATH = '/api/' + ENTITY
METHODS = {'create': 'POST', 'update': 'PUT', 'revise': 'PATCH'}
TEXT = {'description': 'Description', 'notes': 'Notes'}
IDENTITY = ('InstanceID', 'Name', 'Revision', 'IsRevOfRcd')
COLUMNS = (*IDENTITY, 'InstanceLocked', 'IsFrozen', 'Description', 'Notes', 'Status', 'ParametricDataDefType')
ERRORS = (ValueError, TypeError, KeyError, AttributeError, OSError, IndexError)


def contract(operation, op, schemas):
    method = METHODS[operation]
    path = PATH + ('/{key}' if method == 'PUT' else '')
    schema = native.request_body_schema(op, schemas, method, path)
    params = op.get('parameters', [])
    expected = {'name': 'string', 'revision': 'string', 'description': 'string',
                'notes': 'string', 'isRevOfRcd': 'boolean'}
    if (op['requestBody']['content']['application/json']['schema'].get('$ref') != '#/components/schemas/DataCollectionDefEntity'
            or '200' not in op['responses'] or set(schema.get('required', [])) != {'name', 'revision'}
            or len(params) != int(method == 'PUT') or (params and (
                params[0]['in'] != 'path' or params[0]['name'] != 'key' or params[0].get('required') is not True
                or params[0]['schema']['type'] != 'string'))
            or any(schema['properties'][k]['type'] != typ or schema['properties'][k].get('readOnly')
                   for k, typ in expected.items())):
        raise ValueError
    fields = ['description', 'notes']
    if operation == 'create':
        fields = ['name', 'revision', *fields]
    return dict(method=method, path=path, schema=schema, parameters=params, write_enabled=True,
                direct_definition=True, writable_fields=fields, preflight_supported=True,
                preflight_fields=['fields'] if operation == 'create' else
                ['instance_id', 'expected_name', 'expected_revision', 'fields'] +
                (['revision'] if operation == 'revise' else []),
                support_note='仅限独立 DataCollectionDef。首次创建为当前版本，修改仅限当前版，升版保留源 ROR。不得写入派生定义、采集点或分组。')


def text(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or not value.isprintable():
        raise ValueError
    return value


def payload(operation, args):
    if not isinstance(args, dict):
        raise ValueError
    fields = args['fields']
    if not isinstance(fields, dict):
        raise ValueError
    changes = dict(fields)
    if operation == 'create':
        if set(args) != {'fields'}:
            raise ValueError
        name, revision = text(changes.pop('name')), text(changes.pop('revision'))
    else:
        keys = {'instance_id', 'expected_name', 'expected_revision'}
        if args.keys() != keys | {'fields'} | ({'revision'} if operation == 'revise' else set()):
            raise ValueError
        reads.instance(args['instance_id'])
        name, revision = text(args['expected_name']), text(args['expected_revision'])
        if operation == 'revise':
            if text(args['revision']).casefold() == revision.casefold():
                raise ValueError
            revision = args['revision']
    if not changes or changes.keys() - TEXT.keys() or any(not isinstance(v, str) or '\x00' in v for v in changes.values()):
        raise ValueError
    body = dict(name=name, revision=revision, **changes)
    if operation != 'update':
        body['isRevOfRcd'] = operation == 'create'
    return body


async def lookup(name, revision=None, *, current=False):
    match = {'Name': name}
    if current:
        match['IsRevOfRcd'] = True
    if revision:
        match['Revision'] = revision
    expr = ' and '.join(k+' eq '+("'"+v.replace("'", "''")+"'" if isinstance(v,str) else 'true')
                        for k,v in match.items())
    data = await reads.read(ReadContext(1), ENTITY, {'$select': ','.join(IDENTITY), '$filter':expr, '$top':2})
    if _has_next_link(data) or not isinstance(data['value'], list) or len(data['value']) > 1:
        raise ValueError
    return reads.project(data['value'][0], IDENTITY, match) if data['value'] else None


def evidence_sql(name):
    # Bound the only variable to a Unicode literal. No caller-provided SQL identifiers.
    literal = "N'" + text(name).replace("'", "''") + "'"
    return f"""SELECT b.DataCollectionDefName AS DefName,b.RevOfRcdId AS CurrentId,
        b.ChangeCount AS BaseVersion,d.DataCollectionDefId AS DefId,d.DataCollectionDefRevision AS Rev,
        d.ChangeCount AS DataVersion,c.CDOName AS Kind
        FROM DataCollectionDefBase b LEFT JOIN DataCollectionDef d
        ON b.DataCollectionDefBaseId=d.DataCollectionDefBaseId
        LEFT JOIN CDODefinition c ON d.CDOTypeId=c.CDODefID
        WHERE b.DataCollectionDefName={literal} ORDER BY d.DataCollectionDefId"""


async def state(name):
    rows = await query_rows(evidence_sql(name))
    versions = {}
    for row in rows:
        if row['DefName'] != name or row['Kind'] != 'DataCollectionDef':
            raise ValueError
        key = reads.instance(row['DefId'])
        if key in versions:
            raise ValueError
        versions[key] = (text(row['Rev']), reads.instance(row['CurrentId']),
                         sql_number(row['DataVersion'], '版本', integer=True),
                         sql_number(row['BaseVersion'], '基表', integer=True))
    return versions


async def detail(key, name, revision, current):
    data = await reads.read(ReadContext(1), ENTITY, {'$select': ','.join(COLUMNS)}, reads.instance(key))
    row = reads.project(data, COLUMNS, dict(InstanceID=key, Name=name, Revision=revision))
    if (_has_next_link(data) or row['IsFrozen'] is not False or row['InstanceLocked'] is not False
            or row['IsRevOfRcd'] is not current
            or data.get('@odata.type', '#modeling.DataCollectionDefEntity') != '#modeling.DataCollectionDefEntity'):
        raise ValueError
    return row


async def require_persistent_type():
    row, = await query_rows(
        "SELECT c.IsAbstract,t.DBTableName FROM CDODefinition c "
        "JOIN DBTableDefinition t ON t.DBTableID=c.DefaultTableID "
        "WHERE c.CDOName='DataCollectionDef'")
    if sql_boolean(row['IsAbstract'], '抽象类型') or row['DBTableName'] != 'DataCollectionDef':
        raise ValueError


async def before(operation, args, body):
    name, revision = body['name'], body['revision']
    versions = await state(name)
    if operation == 'create':
        if versions or await lookup(name):
            raise ValueError
        return {}, versions
    key, source = args['instance_id'], args['expected_revision']
    if versions[key][0] != source or any(v[1] != key for v in versions.values()):
        raise ValueError
    row = await detail(key, name, source, True)
    if await lookup(name, current=True) != {k: row[k] for k in IDENTITY}:
        raise ValueError
    if operation == 'revise':
        if any(v[0].casefold() == revision.casefold() for v in versions.values()) or await lookup(name, revision):
            raise ValueError
    elif all(row[col] == body[k] for k,col in TEXT.items() if k in body):
        raise ValueError
    return row, versions


async def verify(operation, body, source, previous):
    name, revision = body['name'], body['revision']
    current = operation != 'revise'
    found = await lookup(name, revision)
    key = found['InstanceID']
    versions = await state(name)
    ror = key if current else source['InstanceID']
    if (found['IsRevOfRcd'] is not current or versions[key][0] != revision
            or set(versions) != set(previous) | {key} or any(v[1] != ror for v in versions.values())
            or (operation == 'update' and key != source['InstanceID'])
            or (operation != 'update' and key in previous)
            or any(versions[k][:3] != v[:3] for k,v in previous.items() if k != key)):
        raise ValueError
    expected_current = source if operation == 'revise' else found
    if await lookup(name, current=True) != {k: expected_current[k] for k in IDENTITY}:
        raise ValueError
    row = await detail(key, name, revision, current)
    if operation == 'revise' and await detail(ror, name, source['Revision'], True) != source:
        raise ValueError
    expected = {col:body[k] for k,col in TEXT.items() if k in body}
    if source:
        for col in ('Description','Notes','Status','ParametricDataDefType'):
            expected.setdefault(col, source[col])
    if any(row[k] != v for k,v in expected.items()):
        raise ValueError
    return key


async def handle(operation, args, *, preview=False):
    stage = 'contract'
    out = dict(entity=ENTITY, submission_state='not_submitted', direct_definition=True)
    try:
        method = METHODS[operation]
        path = PATH + ('/{key}' if operation == 'update' else '')
        op, schemas = await native.read_operation_contract(ENTITY, method, path)
        info = contract(operation, op, schemas)
        if preview:
            out.update(info)
            if args is None:
                return raw_json(out)
        stage = 'fields'
        body = payload(operation, args)
        stage = 'persistent_type'
        await require_persistent_type()
        stage = 'identity'
        source, previous = await before(operation, args, body)
        if preview:
            out['preflight'] = dict(status='checks_passed', submission_state='not_submitted', write_permission='unverified')
            return raw_json(out)
        if await before(operation, args, body) != (source, previous):
            raise ValueError
        stage = 'submission'
        out.update(submission_state='unknown', readback_required=True, request_evidence={})
        reply = await native.request(method, path.format(key=args.get('instance_id')), body=body,
                                     response_formatter=raw_json, request_evidence=out['request_evidence'])
        if out['request_evidence'].get('http_status',200) != 200 or not native._acknowledged(reply, method, strict=True):
            raise ValueError
        stage = 'readback'
        key = await verify(operation, body, source, previous)
        out.update(submission_state='acknowledged', instance_id=key, readback_required=False,
                   revision_verified=True, verified_fields=[col for k,col in TEXT.items() if k in body])
    except ERRORS:
        out['stage'] = stage
        if out['submission_state'] == 'unknown':
            out['warning'] = '提交或回读未确认，请核对原请求及版本，禁止重发。'
        else:
            out.update(write_enabled=False, error='请核实独立采集定义契约、名称、版本、实例类型、保护状态和元数据字段。')
            if preview and args is not None:
                out['preflight'] = dict(status='blocked', stage=stage, submission_state='not_submitted')
    return raw_json(out)
