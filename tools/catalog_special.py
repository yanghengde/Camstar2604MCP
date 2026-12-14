"""Restricted special definitions. Server profiles bind the object and approved settings."""
import json
import os
import re
from typing import Literal, get_args

import httpx

from tools import catalog_connections as net

EXT = 'ExternalPermissions'
SIGN = 'ModelingESigReqs'
LOG = 'OperatorLogs'
GROUP = 'V4_SystemSecurityGroups'
SUMMARY = 'SummaryTableDefs'
IMAGE = 'isImages'
Entity = Literal['ExternalPermissions', 'ModelingESigReqs', 'OperatorLogs',
                 'V4_SystemSecurityGroups', 'SummaryTableDefs', 'isImages']
CREATE = frozenset(get_args(Entity))
UPDATE = CREATE - {SUMMARY, IMAGE}
PREFIX = 'CAMSTAR_SPECIAL_PROFILE_'
OPS = ('create', 'update', 'delete', 'freeze')
REFS = {k + 'Requirement' for k in OPS}
CLEAR = {k + 'ReqClearInherit' for k in OPS}
FLAGS = {'appendToTable', 'forceExecute', 'forceRefresh', 'isEnabled', 'isManuallyExecuted', 'isView'}
SETTINGS = {
    EXT: {'srcApplication', 'srcLevel', 'srcModule'},
    GROUP: {'domainName', 'fullName'},
    SIGN: REFS,
    LOG: {'resource', 'logEntryTypeGroup'},
    SUMMARY: {'sourceSchema', 'sourceTable', 'columns', 'targetSchema', 'targetTableName'},
    IMAGE: {'identifier'},
}
OUTPUT = {
    EXT: SETTINGS[EXT] | {'required'},
    GROUP: SETTINGS[GROUP],
    SIGN: REFS | CLEAR,
    LOG: {'namedDataObject', 'logEntryTypeGroup', 'logObjectType', 'objectInstanceId',
          'isContainer', 'isNDO', 'isRDO', 'isQualityObject'},
    SUMMARY: {'summarySQL', 'targetSchema', 'targetTableName'} | FLAGS,
    IMAGE: {'revision', 'identifier', 'authenticationType', 'uploadFile', 'isAttachment', 'isRevOfRcd', 'status'},
}
REQUIRED = {g: {'name'} for g in CREATE}
REQUIRED.update({SIGN: set(), IMAGE: {'name', 'revision'}, SUMMARY: {'name', 'summarySQL', 'targetTableName'}})
EDM = {'srcApplication':'SRCApplication', 'srcLevel':'SRCLevel', 'srcModule':'SRCModule'}
SNAPSHOT = {
    SIGN: {'Resolved' + op.title() + 'Req' for op in OPS} | {op.title() + 'ResolvedAt' for op in OPS},
    LOG: {'Container', 'QualityObject', 'RevisionedObject'},
    IMAGE: {'XShareURN'},
}
META = {'description', 'notes'}


def column(k):
    return EDM.get(k, k[0].upper() + k[1:])


def handles(g, method):
    return (method == 'POST' and g in CREATE) or (method == 'PUT' and g in UPDATE)


def scope(g, method, schema):
    create = method == 'POST'
    keys = META | ({'name'} if create else set()) | ({'revision'} if g == IMAGE else set())
    props = schema['properties']
    valid = handles(g, method) and set(schema.get('required', [])) == REQUIRED[g]
    for k in OUTPUT[g] | META | {'name'}:
        prop = props.get(k, {})
        if k in REFS | {'namedDataObject', 'logEntryTypeGroup'}:
            ok = prop.get('$ref') == '#/components/schemas/NamedObjectRef'
        else:
            typ = 'string'
            if k in FLAGS | CLEAR | {'required', 'uploadFile', 'isAttachment', 'isRevOfRcd',
                                      'isContainer', 'isNDO', 'isRDO', 'isQualityObject'}:
                typ = 'boolean'
            elif k in {'status', 'authenticationType', 'logObjectType'}:
                typ = 'integer'
            ok = prop.get('type') == typ
        if not ok or prop.get('readOnly') or prop.get('writeOnly'):
            valid = False
    return dict(write_enabled=valid, writable_fields=sorted(keys) if valid else [],
                special_profile_required=True, profile_fields=sorted(SETTINGS[g]) if create else [],
                support_note=('服务端 special_profile 绑定目标和创建参数。修改仅限描述、备注，不修改关联。'
                              if valid else '特殊业务契约已变化，停止提交。'))


def profile(g, method, args):
    create = method == 'POST'
    keys = {'fields', 'special_profile'} | (set() if create else {'instance_id', 'expected_name'})
    if not isinstance(args, dict) or set(args) != keys:
        raise ValueError
    alias, fields = args['special_profile'], args['fields']
    allowed = META | ({'name'} if create else set()) | ({'revision'} if g == IMAGE else set())
    if (not isinstance(alias, str) or not re.fullmatch('[A-Z0-9_]{1,64}', alias)
            or not isinstance(fields, dict) or not fields or fields.keys() - allowed
            or any(not isinstance(v, str) or '\x00' in v for v in fields.values())):
        raise ValueError
    binding = dict(entity=g, name=fields['name'] if create else args['expected_name'])
    if not net.text(binding['name']):
        raise ValueError
    if not create:
        if not net.valid_id(args['instance_id']):
            raise ValueError
        binding['instance_id'] = args['instance_id']
    if g == IMAGE:
        if not net.text(fields['revision']):
            raise ValueError
        binding['revision'] = fields['revision']
    cfg = json.loads(os.environ[PREFIX + alias])
    settings = cfg.pop('settings') if create else {}
    if cfg != binding or not isinstance(settings, dict) or (create and settings.keys() != SETTINGS[g]):
        raise ValueError
    return binding.get('instance_id'), dict(fields, name=binding['name']), settings


def summary(s):
    cols = s['columns']
    if not isinstance(cols, list) or not 1 <= len(cols) <= 64:
        raise ValueError
    parts = [s[k] for k in ('sourceSchema','sourceTable','targetSchema','targetTableName')]
    if (not all(isinstance(x, str) and re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,127}', x) for x in parts + cols)
            or len(set(x.lower() for x in cols)) != len(cols)
            or parts[1].lower() == parts[3].lower()):
        raise ValueError
    sql = 'SELECT ' + ', '.join('[' + c + ']' for c in cols) + f' FROM [{parts[0]}].[{parts[1]}]'
    return dict(summarySQL=sql, targetSchema=parts[2], targetTableName=parts[3], **dict.fromkeys(FLAGS, False))


async def reference(http, g, value):
    if (not isinstance(value, dict) or value.keys() != {'name', 'instanceId'}
            or not net.text(value['name']) or not net.valid_id(value['instanceId'])):
        raise ValueError
    path = '/api/' + g
    if await net.locate(http, path, value['name']) != value['instanceId']:
        raise ValueError
    row = await net.read(http, path + '/' + value['instanceId'], {'$select': 'Name,InstanceID'})
    if row['Name'] != value['name'] or row['InstanceID'] != value['instanceId']:
        raise ValueError
    return value


async def build(http, g, s):
    if g == SIGN:
        return {k: await reference(http, 'ESigRequirements', s[k]) for k in sorted(REFS)}
    if g == LOG:
        obj = await reference(http, 'Resources', s['resource'])
        group = await reference(http, 'LogEntryTypeGroups', s['logEntryTypeGroup'])
        return dict(namedDataObject=obj, objectInstanceId=obj['instanceId'], logEntryTypeGroup=group,
                    logObjectType=0, isNDO=True, isContainer=False, isRDO=False, isQualityObject=False)
    if g == SUMMARY:
        return summary(s)
    if not all(net.text(v) for v in s.values()):
        raise ValueError
    if g == IMAGE:
        if not net.https(s['identifier']):
            raise ValueError
        return dict(s, authenticationType=20, uploadFile=False, isAttachment=False, isRevOfRcd=True, status=1)
    return dict(s, required=False) if g == EXT else s


def ref_matches(actual, expected):
    return (isinstance(actual, dict) and actual.get('Name') == expected['name']
            and actual.get('InstanceId', actual.get('InstanceID')) == expected['instanceId'])


def verify(g, row, expected):
    for k, v in expected.items():
        if isinstance(v, dict):
            if not ref_matches(row[k], v):
                raise ValueError
        elif type(row[k]) is not type(v) or row[k] != v:
            raise ValueError
    if g == SIGN:
        for op in OPS:
            if (row[column(op+'ReqClearInherit')] is not False
                    or not ref_matches(row['Resolved'+op.title()+'Req'], expected[column(op+'Requirement')])):
                raise ValueError
    if g == IMAGE and row['XShareURN'] not in (None, ''):
        raise ValueError
    if g == LOG and any(row[k] is not None for k in SNAPSHOT[LOG]):
        raise ValueError


async def change(g, method, args, schema, *, preview):
    result = dict(entity=g, submission_state='not_submitted', write_permission='unverified')
    stage = 'contract'
    try:
        if not scope(g, method, schema)['write_enabled']:
            raise ValueError
        stage = 'profile'
        key, body, settings = profile(g, method, args)
        path = '/api/' + g
        stage = 'tls'
        async with net.client() as http:
            stage = 'identity'
            if await net.locate(http, path, body['name']) != key:
                raise ValueError
            columns = {column(k) for k in OUTPUT[g]} | SNAPSHOT.get(g, set())
            projection = dict.fromkeys(columns)
            projection['Name'] = body['name']
            if key:
                stage = 'target'
                before = await net.detail(http, path, key, projection)
                stage = 'stability'
                if before != await net.detail(http, path, key, before):
                    raise ValueError
            else:
                stage = 'settings'
                body.update(await build(http, g, settings))
            expected = {column(k): v for k, v in body.items()}
            if preview:
                return dict(result, status='checks_passed', validated_fields=sorted(expected))
            url = net.CAMSTAR_BASE_URL.rstrip('/') + path + ('/' + key if key else '')
            headers = net.get_headers()
            stage = 'submission'
            result.update(submission_state='unknown', readback_required=True)
            reply = await http.request(method, url, headers=headers, json=body)
            net.check_reply(reply, method)
            stage = 'readback'
            found = await net.locate(http, path, body['name'])
            if not found or (key and found != key):
                raise ValueError
            after = await net.detail(http, path, found, projection)
            if key:
                if after != {**before, **expected}:
                    raise ValueError
            else:
                verify(g, after, expected)
        result.pop('write_permission')
        result.update(instance_id=found, submission_state='acknowledged', readback_required=False,
                      field_checks=dict.fromkeys(sorted(expected), True))
        if g == IMAGE:
            result.update(file_reference_verified=True, file_content_verified=False)
    except (ValueError, TypeError, OSError, KeyError, AttributeError, httpx.HTTPError, httpx.InvalidURL,
            OverflowError, IndexError):
        result.update(stage=stage)
        if result['submission_state'] == 'unknown':
            result['warning'] = '提交结果未完整核实，请只读复查原目标，不要重发。'
        else:
            result.update(status='blocked', error='请核实绑定配置、字段契约、引用及目标状态。')
    return result
