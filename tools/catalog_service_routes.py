"""Explicit service routes that cannot be inferred from an ordinary entity name."""
import json
from tools import catalog_bound_load as bound
from typing import Literal

from tools import catalog_events as events, catalog_context_events as ctx, catalog_security_events as security
from tools import catalog_base_maintenance as bases, catalog_maintenance_put as put
from tools import catalog_maintenance_scope as scope, modeling_maintenance as native
from tools.modeling_details import raw_json

EventScope = Literal['draft','identity','collection_load','bound_load']
Scope = Literal['draft','identity','collection_load','package','review','bound_load']
GENERIC = 'SubentityMaintenance'
CHILDREN = {ctx.ASSIGNED,ctx.ROLE,ctx.TRAINING,ctx.PAGE}
COLLECTION = (scope.CONTEXT - ctx.DRAFTS) | {security.PERMISSIONS}
NAMED = {'ResourceMaint','SPCControlMaint','CIOUserQueryMaint','ES_DictionaryMaintEx'}


def mode(group, operation, keyed):
    if operation == 'update':
        return 'package' if keyed and group in scope.PACKAGE_SERVICES | scope.ContextPackage else None
    if operation not in native.EVENT_OPERATIONS:
        return None
    if keyed:
        if group in bound.GROUPS:
            return 'bound_load'
        return 'identity' if group in NAMED | {GENERIC} else None
    if operation == 'advanced_event' and group in COLLECTION:
        return 'collection_load'
    if group in scope.BLOCKED or (operation == 'perform_event' and group in scope.CONTEXT | {security.PERMISSIONS}):
        return 'draft'
    return None


def missing_evidence(group, operation, keyed):
    if group in security.V4:
        if operation=='update':
            return ['permission_snapshot','effective_scope','rollback']
        if keyed:
            return ['service_instance_key','subject_binding']
        return ['subject_parameter_contract']
    return {
        'ProcessTimerMaint':['request_transaction_correlation','revision_echo'],
        'RolePermissionsMaint':['permission_type_readback','service_authorization'],
        'SetSessionFilterTagMaint':['session_scope','filter_tag_restore'],
        'WIPMsgMaint':['message_type','detail_binding','parent_package_semantics'],
    }[group]


def blocker(group, operation, keyed):
    if group in security.V4:
        if operation=='update':
            return '权限 PUT 缺少可独立核实的授权差异及回退契约。'
        if keyed:
            return '无法证明路径键与安全主体或会话的绑定。'
        return '普通集合事件没有主体上下文。请明确使用无键 advanced_event 的主体加载。'
    return {
        'ProcessTimerMaint':'历史 Load 未回显目标，事务与请求尚未关联。',
        'RolePermissionsMaint':'权限分类与目标绑定不可独立回读，历史详情拒绝 13369354。',
        'SetSessionFilterTagMaint':'员工映射已核实，未确认会话标签变更范围及恢复方式。',
        'WIPMsgMaint':'管理记录与父对象可核对，明细键、消息类型及变更包归属未核实。',
    }[group]


async def route(group, operation, keyed, fmt, selected, args, *, preview=False, child=None, schema_name=''):
    if (selected=='review' and preview and args is None and child is None
            and operation in (*native.EVENT_OPERATIONS,'update') and (keyed or operation!='update')
            and mode(group,operation,keyed) in (None,'bound_load')
            and (group in security.V4 or group in {'ProcessTimerMaint','SetSessionFilterTagMaint','WIPMsgMaint'}
                 or (group==security.PERMISSIONS and operation=='update'))):
        svc = native.MaintenanceService(group,'','item')
        info = json.loads(await native.get_contract(svc,operation,keyed,fmt,schema_name))
        if mode(group,operation,keyed)=='bound_load':
            info['available_scope']='bound_load'
        else:
            info['missing_evidence']=missing_evidence(group,operation,keyed)
        info.update(write_enabled=False,preflight_supported=False,submission_state='not_submitted',
                    support_note=bound.describe(group)['support_note'] if 'available_scope' in info else blocker(group,operation,keyed),native_scope='review')
        return raw_json(info)
    if not selected or selected != mode(group, operation, keyed) or (schema_name and args is not None):
        raise ValueError('请核对 native_scope、服务、操作及键类型。')
    generic = keyed and group==GENERIC
    transport = selected=='package' and group=='DataTransportMaint'
    if generic or transport:
        choices = sorted(CHILDREN) if generic else bases.candidates(group, operation, package_only=True)
        if child is None and preview and args is None:
            return raw_json(dict(native_scope=selected, concrete_entity_required=True, concrete_entities=choices,
                                 write_enabled=False, submission_state='not_submitted'))
        if child not in choices:
            raise ValueError('必须明确指定契约允许的 concrete_entity。')
    elif child is not None:
        raise ValueError('此路由不允许指定子类。')
    if selected=='package' and group in scope.ContextPackage:
        from tools import catalog_context_package
        return await catalog_context_package.handle(group, child or group, fmt, args, preview, schema_name)
    if selected=='package':
        return await put.handle(group, fmt, args=args, preview=preview, schema_name=schema_name, concrete_entity=child)
    if not keyed and fmt=='auto':
        fmt = 'path'
    if not keyed and fmt!='path':
        raise ValueError('集合事件不能带键。')
    if args is not None:
        if selected=='collection_load' and group==security.PERMISSIONS and (
                not isinstance(args,dict) or not security.text(args.get('expected_name'))):
            raise ValueError('权限加载需要精确名称。')
        if not isinstance(args,dict) or args.get('event_name') != ('New' if selected=='draft' else 'Load'):
            raise ValueError('事件与所选原生路径不匹配。')
        if selected=='draft' and set(args) != {'event_name'}:
            raise ValueError('空表单仅接受 New。')
    try:
        if selected=='collection_load' and group==security.PERMISSIONS:
            raw = await security.handle(group,operation,True,fmt,args=args,preview=preview,
                                        schema_name=schema_name,collection_load=True)
        else:
            async with scope.channel(group, not preview or args is not None):
                if generic or selected in ('collection_load','bound_load'):
                    raw = await ctx.invoke(child if generic else group,operation,True,fmt,args,preview,schema_name,
                                           collection_load=not keyed,generic_child=generic)
                else:
                    svc = native.MaintenanceService(group,scope.PACKAGE_TARGETS.get(group,''),'item')
                    raw = await events._handle(group,operation,keyed,fmt,args,preview,schema_name,svc)
    except scope.ChannelError:
        return raw_json(scope.channel_failure(preview=preview))
    result = json.loads(raw)
    result.update(native_scope=selected, verified_tls_required=True, entity=group)
    if preview:
        result.update(event_entity=group, keyed=keyed)
        if generic:
            result.update(concrete_entity=child, concrete_entity_required=True)
        if selected=='collection_load':
            result.update(target_binding='beforeEventData.objectToChange',
                          support_note='明确传入 instance_id 和上下文。只向无键高级路径发送一个 Load。')
        if selected=='draft':
            result.update(support_note='仅 New 初始化空表单，不携带父对象、授权、业务字段或第二事件。可能产生审计。')
    return raw_json(result)
