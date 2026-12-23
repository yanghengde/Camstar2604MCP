"""Basic attributes only. No connector, system-setting, membership or lifecycle writes."""
from typing import Literal, get_args

from tools import catalog_reads as reads, modeling_maintenance as native
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext

Entity = Literal[
    'ComputerGroups', 'Computers', 'FeederBankFamilies', 'FeederBankGroups', 'FeederBanks',
    'FeederFamilies', 'FeederGroups', 'FeederSlots', 'Feeders', 'Params', 'ProductConversionPlans',
    'SupplierProfiles', 'TDAReasons', 'isDefectReasonGroups', 'isDefectSeverities',
    'isDeviceFamilies', 'isDeviceGroups', 'isDevices', 'isInventoryLocationFamilies',
    'isInventoryLocations', 'isMaterialQueues', 'isRepairActionGroups', 'isRepairActions',
]
ENTITIES = frozenset(get_args(Entity))
TEXT = {'description', 'notes'}


def checked_schema(entity, contract):
    method, path, op, schemas = contract
    model = reads.SUPPLEMENT_FORMS[entity][2]
    schema = native.request_body_schema(op, schemas, method, path)
    if (method not in ('POST', 'PUT') or '200' not in op.get('responses', {})
            or op['requestBody']['content']['application/json']['schema'].get('$ref') != '#/components/schemas/'+model
            or set(schema.get('required', [])) != {'name'}
            or any(schema['properties'][k].get('type') != 'string' or schema['properties'][k].get('readOnly')
                   for k in TEXT | {'name'})):
        raise ValueError('扩展目录写入契约已变化。')
    return schema


async def record(ctx, entity, ref):
    key = ref.get('InstanceID')
    if key is None:
        target = await reads.detail(entity, ref['Name'], None, None, identity_only=True)
        if not target['complete']:
            raise ValueError('无法唯一定位新增对象。')
        key = target['data']['InstanceID']
    key = reads.instance(key)
    selected = ('InstanceID', 'Name', 'IsFrozen', 'InstanceLocked', 'Description', 'Notes')
    row = await reads.read(ctx, entity, {'$select': ','.join(selected)}, key)
    if _has_next_link(row) or row.get('InstanceID') != key or row.get('Name') != ref['Name']:
        raise ValueError('目录对象身份不一致。')
    if row.get('IsFrozen') is not False or row.get('InstanceLocked') is not False:
        raise ValueError('对象已冻结、锁定或状态不完整。')
    return reads.project(row, selected[:4], {'InstanceID':key, 'Name':ref['Name']}) | {
        k:row[k] for k in selected[4:] if k in row and (row[k] is None or isinstance(row[k], str))}


async def prepare(entity, contract, fields, *, key=None, name=None):
    schema = checked_schema(entity, contract)
    creating = contract[0] == 'POST'
    if not isinstance(fields, dict) or not fields or fields.keys() - (TEXT | {'name'} if creating else TEXT):
        raise ValueError('新增传 name 和可选 description、notes，修改仅传 description 或 notes。')
    if creating:
        name = fields.get('name')
    body = dict(fields, name=name)
    if any(not isinstance(v, str) or not v.strip() or v != v.strip() or '\x00' in v for v in body.values()):
        raise ValueError('仅接受非空文本，禁止隐式清空字段。')
    if native.normalize_modeling_payload(entity, body, schema, contract[3], strict=True) != body:
        raise ValueError('请求字段与现场模型不一致。')
    if creating:
        page = await reads.page(ReadContext(1), entity, {'Name':name}, 0, 1, identity_only=True)
        if not page['complete'] or page['rows']:
            raise ValueError('名称已存在或查重结果不完整。')
    else:
        target = await record(ReadContext(1), entity, dict(InstanceID=reads.instance(key), Name=name))
        if all(target.get(k.title()) == v for k, v in fields.items()):
            raise ValueError('目标字段未变化。')
    return body
