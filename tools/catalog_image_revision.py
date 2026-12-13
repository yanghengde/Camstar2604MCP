"""Metadata-only image update and revision. Never accept, return, upload or fetch file references."""
from core.http_client import request
from tools import catalog_reads as reads, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext

ENTITY = 'isImages'
PATH = '/api/isImages'
METADATA = {'description': 'Description', 'notes': 'Notes'}
IDENTITY = ('InstanceID', 'Name', 'Revision', 'IsRevOfRcd')
FILE = ('Identifier', 'FileName', 'FileLocation', 'FileVersion', 'AuthenticationType', 'IsAttachment',
        'UploadFile', 'XShareURN')
COLUMNS = (*IDENTITY, 'IsFrozen', 'InstanceLocked', 'Status', *FILE, *METADATA.values())


def contract(op, schema):
    props = schema.get('properties', {})
    expected = {'name': 'string', 'revision': 'string', 'isRevOfRcd': 'boolean',
                'description': 'string', 'notes': 'string'}
    if ('200' not in op.get('responses', {}) or any(p.get('required') for p in op.get('parameters', []))
            or set(schema.get('required', [])) != {'name', 'revision'}
            or any(props.get(k, {}).get('type') != typ or props[k].get('readOnly') for k, typ in expected.items())):
        raise ValueError('图像升版契约已变化。')
    return dict(write_enabled=True, writable_fields=list(METADATA), actions=['create_revision'],
                preflight_supported=True, preflight_input='instance_id,name,revision,new_revision,fields',
                support_note='仅限现行非附件、非上传且无 XShare 引用的外部图像。只提交描述或备注和版本身份，'
                             '不切换 ROR。回读比对文件引用，不下载文件或证明文件内容相同。')


def validate(options):
    if not isinstance(options, dict) or options.keys() != {'instance_id','name','revision','new_revision','fields'}:
        raise ValueError('须提供 instance_id、name、revision、new_revision、fields。')
    reads.instance(options['instance_id'])
    for key in ('name', 'revision', 'new_revision'):
        value = options[key]
        if not isinstance(value, str) or not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError('名称或版本无效。')
    if options['new_revision'].casefold() == options['revision'].casefold():
        raise ValueError('目标版本须不同于源版本。')
    fields = options['fields']
    if (not isinstance(fields, dict) or not fields or fields.keys() - METADATA.keys()
            or any(not isinstance(v, str) or '\x00' in v for v in fields.values())):
        raise ValueError('fields 只接受 description、notes 字符串。')


async def lookup(name, revision=None):
    filters = {'Name': name, 'Revision': revision} if revision else {'Name': name, 'IsRevOfRcd': True}
    expression = ' and '.join(k + ' eq ' + ("'" + v.replace("'", "''") + "'" if isinstance(v, str) else 'true')
                              for k, v in filters.items())
    data = await reads.read(ReadContext(1), ENTITY,
                            {'$select': ','.join(IDENTITY), '$filter': expression, '$top': 2})
    rows = data.get('value')
    if not isinstance(rows, list) or len(rows) > 1 or _has_next_link(data):
        raise ValueError('无法唯一核实图像版本。')
    return reads.project(rows[0], IDENTITY, filters) if rows else None


async def detail(key, name, revision, current):
    data = await reads.read(ReadContext(1), ENTITY, {'$select': ','.join(COLUMNS)}, reads.instance(key))
    row = reads.project(data, COLUMNS, {'InstanceID': key, 'Name': name, 'Revision': revision})
    if (_has_next_link(data) or row['IsRevOfRcd'] is not current or row['IsFrozen'] is not False
            or row['InstanceLocked'] is not False or row['IsAttachment'] is not False
            or row['UploadFile'] is not False or row['XShareURN'] not in (None, '')
            or row['AuthenticationType'] != 20 or not isinstance(row['Identifier'], str)
            or not row['Identifier'].strip() or type(row['Status']) is not int or row['Status'] not in (1, 2)):
        raise ValueError('图像版本、保护状态或文件引用不满足升版条件。')
    return row


async def current(key, name, revision, new_revision=None):
    reads.instance(key)
    for value in (name, revision):
        if not isinstance(value, str) or not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError('名称或版本无效。')
    source = await detail(key, name, revision, True)
    if new_revision is not None and await lookup(name, new_revision) is not None:
        raise ValueError('目标版本已存在。')
    if await lookup(name) != {k: source[k] for k in IDENTITY}:
        raise ValueError('当前 ROR 未唯一匹配指定源。')
    if await detail(key, name, revision, True) != source:
        raise ValueError('源图像在检查期间发生变化。')
    return source


async def inspect(options):
    validate(options)
    return await current(options['instance_id'], options['name'], options['revision'], options['new_revision'])


async def update(key, name, revision, fields):
    before = await current(key, name, revision)
    expected = {**before, **{METADATA[k]: v for k, v in fields.items()}}
    result = dict(entity=ENTITY, instance_id=key, submission_state='unknown',
                  readback_required=True, file_content_verified=False)
    try:
        payload = dict(name=before['Name'], revision=before['Revision'], **fields)
        reply = await request('PUT', PATH + '/' + key, body=payload, response_formatter=raw_json)
        if not native._acknowledged(reply, 'PUT', strict=True) or await current(key, name, revision) != expected:
            raise ValueError
        result.update(submission_state='acknowledged', readback_required=False, file_reference_verified=True,
                      current_revision=revision, field_checks={METADATA[k]: True for k in fields})
    except (ValueError, TypeError, AttributeError, KeyError, OSError):
        result['warning'] = '图像修改未完整核实，请只读复查原版本和文件引用，禁止自动重发。'
    return result


async def preflight(options):
    await inspect(options)
    return dict(status='checks_passed', submission_state='not_submitted', write_permission='unverified',
                validated_fields=sorted(options['fields']), file_content_verified=False)


async def revise(options, op, schema):
    contract(op, schema)
    source = await inspect(options)
    name, new, fields = options['name'], options['new_revision'], options['fields']
    payload = dict(name=name, revision=new, isRevOfRcd=False, **fields)
    result = dict(entity=ENTITY, submission_state='unknown', revision_verified=False,
                  readback_required=True, file_content_verified=False)
    try:
        reply = await request('PATCH', PATH, body=payload, response_formatter=raw_json)
        if not native._acknowledged(reply, 'PATCH', strict=True):
            raise ValueError
        target = await lookup(name, new)
        if (not target or target['InstanceID'].casefold() == source['InstanceID'].casefold()
                or target['IsRevOfRcd'] is not False):
            raise ValueError
        after = await detail(target['InstanceID'], name, new, False)
        if (any(source[k] != after[k] for k in (*FILE, 'Status'))
                or any(after[col] != fields.get(k, source[col]) for k, col in METADATA.items())
                or await lookup(name) != {k: source[k] for k in IDENTITY}
                or await detail(source['InstanceID'], name, source['Revision'], True) != source):
            raise ValueError
        result.update(submission_state='acknowledged', revision_verified=True, readback_required=False,
                      instance_id=target['InstanceID'], current_revision=source['Revision'], file_reference_verified=True)
    except (ValueError, TypeError, AttributeError, KeyError, OSError):
        result['warning'] = '升版回执、文件引用或 ROR 未完整核实，请只读复查，禁止自动重发。'
    return result
