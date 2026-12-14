"""Explicit child selection only. Never write a base endpoint or try another type."""
import json
from typing import Literal, get_args

from tools import catalog_reads as reads
from tools.modeling_details import raw_json

Base = Literal['Applications', 'Bills', 'DataCollectionDefs', 'DataTransports', 'MaintenanceReqs',
               'NamedDataObjectEntitySubEntities', 'ObjectGroups', 'ProcessLists', 'ProcessObjectTemplates',
               'RevisionedObjectEntitySubEntities', 'UIProviderComponents', 'UserCodes', 'UserCodeWithWMs']
BASES = frozenset(get_args(Base))
COLLECTIONS = {'UserDataCollectionDefs': 'user', 'DataPointCollectionDefs': 'point'}
PLANS = {'BOMs', *COLLECTIONS}
CHILDREN = {g: frozenset(reads.IDENTITY_TYPES.get(g, reads.SUBTYPES.get(g, ()))) for g in BASES}
CHILDREN['DataCollectionDefs'] = frozenset(COLLECTIONS)


def choices(base, operation, writable):
    if base not in BASES or operation not in ('create', 'update'):
        raise ValueError('仅支持明示基类的创建和修改分派。')
    return sorted((CHILDREN[base] & (writable | PLANS)) - BASES)


def resolve(base, child, operation, writable):
    if child is None and base not in BASES:
        return base
    if not isinstance(child, str) or child not in choices(base, operation, writable):
        raise ValueError('请按 get_catalog_contract 的 concrete_entities 明确指定可写子类。不会改写基类。')
    return child


def summary(base, operation, writable):
    children = choices(base, operation, writable)
    return dict(base_entity=base, write_enabled=False, concrete_entities=children,
                plan_entities=sorted(PLANS.intersection(children)), concrete_entity_required=True,
                support_note='不可直接写入基类。指定 concrete_entity 后按子类契约执行，plan_entities 仅准备确认计划。')


def plan_contract(base, child, operation):
    from tools import bom_modeling, collection_modeling
    bom = child == 'BOMs'
    module = bom_modeling if bom else collection_modeling
    return dict(base_entity=base, concrete_entity=child, action=operation,
                write_enabled=False, confirmation_required=True, mode='prepare_only',
                prepare_tool='prepare_bom_change' if bom else 'prepare_data_collection_definition',
                execute_tool='execute_bom_change' if bom else 'execute_data_collection_change',
                **({} if bom else {'kind': COLLECTIONS[child]}),
                fields=['name', 'revision', 'changes'] if operation == 'create' else ['changes'],
                changes_schema=module.CHANGE_SCHEMA,
                support_note='只生成待确认计划。修改用 instance_id、expected_name、expected_revision 指定目标，确认后用专用执行工具。')


async def prepare(base, child, operation, fields, *, key=None, name=None, revision=None):
    from tools import bom_modeling, collection_modeling
    info = plan_contract(base, child, operation)
    if not isinstance(fields, dict) or set(fields) != set(info['fields']) or not isinstance(fields['changes'], dict):
        raise ValueError('专用计划的 fields 必须按契约提供 changes，创建时另传 name、revision。')
    if operation == 'create':
        name, revision = fields['name'], fields['revision']
    else:
        reads.instance(key)
    if any(not isinstance(v, str) or not v.strip() or v != v.strip() for v in (name, revision)):
        raise ValueError('请明确提供名称和版本。')
    args = dict(action=operation, name=name, revision=revision, changes=fields['changes'], expected_instance_id=key)
    if child == 'BOMs':
        raw = await bom_modeling.prepare_bom_change(**args)
    else:
        raw = await collection_modeling.prepare_data_collection_definition(kind=COLLECTIONS[child], **args)
    result = json.loads(raw)
    result.update(submission_state='not_submitted', base_entity=base, concrete_entity=child)
    if result.get('plan_id') and result.get('plan_digest'):
        result.update(execute_tool=info['execute_tool'], confirmation_required=True)
    return raw_json(result)
