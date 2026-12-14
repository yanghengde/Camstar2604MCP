"""P5-30 fixed service names, offline only. Check every mapped wire and all rejected routes."""
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_30 as review
from tests.test_modeling_p5_22 import sample, ROW, contract as child_contract
from tests.test_modeling_p5_23 import ARGS, FIELDS, member, run, io, contract
from tests.test_modeling_p5_24 import contract as security_contract
from tools import catalog_modeling as c, catalog_service_routes as routes

ctx, put = routes.ctx, routes.put


def wire(svc,method,path):
    group = svc.name
    op,root,schemas = contract(svc,method,path)
    if group in ctx.scope.ContextPackage:
        _,form,models = child_contract(svc,method,path)
        models['SubentityRef']['properties']['cdoTypeName'] = dict(type='string')
        schemas.update(models)
        if group==routes.GENERIC:
            models[group]['properties']['parentDataObject'] = {'$ref':'#/components/schemas/BaseObjectRef'}
        if method=='POST':
            root = form
        else:
            root['properties'].update(models[group]['properties'])
            schemas[group] = root
    if group==routes.security.PERMISSIONS:
        _,root,schemas = security_contract(svc,method,path)
    if '{key}' not in path:
        op['parameters'] = []
        if path.endswith('/PerformEvent'):
            root['properties'].pop('data',None)
    return op,root,schemas


@pytest.fixture
def mocks(io,monkeypatch):
    read,send,swagger,query = io
    swagger.side_effect = wire
    monkeypatch.setattr(ctx,'CAMSTAR_QUERY_BASE_URL','https://fake.invalid')
    monkeypatch.setattr(ctx,'query_rows',AsyncMock(return_value=[ROW]))
    async def submit(method,path,**kw):
        body = kw['body']
        data = body.get('data',body.get('beforeEventData',body))
        return json.dumps(dict(data,ObjectChanges=dict(MfgCalendarShifts=[],Password='secret')))
    send.side_effect = submit
    query.side_effect = [member(0),member(0),member(1)]
    return io


@pytest.mark.parametrize('row',review.baseline(),ids=lambda r:r['归一化操作'])
def test_inventory(mocks,row):
    read,send,swagger,query = mocks
    group,path = row['分组'],row['归一化操作']
    op = review.OPS[row['动作']]
    keyed = '{key}' in path
    selected = routes.mode(group,op,keyed)
    if selected=='bound_load':
        selected=None  # Exercise the historical review and reject legacy execution modes.
    params = dict(entity=group,native_scope=selected or 'review')
    if not selected:
        check = run(c.get_catalog_contract(**params,operation=op,maintenance=True,keyed=keyed))
        assert check['support_note'] and not check['write_enabled']
        if op=='update':
            result = run(c.update_catalog_maintenance(group,**ARGS,fields=FIELDS,native_scope='package'))
        else:
            result = run(c.perform_catalog_maintenance_event(group,'Load',advanced=op=='advanced_event',
                         native_scope='identity' if keyed else 'draft',**ARGS))
        assert result['submission_state']=='not_submitted'
        send.assert_not_awaited()
        return
    child = group
    if group=='DataTransportMaint':
        params['concrete_entity']='FTPTransports'
    if keyed and group==routes.GENERIC:
        child = params['concrete_entity']=ctx.TRAINING
    if selected=='draft':
        args = dict(event_name='New')
    elif child in ctx.scope.CONTEXT:
        args = sample(child)
        if child==ctx.PAGE:
            ctx.query_rows.return_value=[dict(ROW,RelatedID=1)]
        async def target(entity,key,params):
            name = 'parent' if key=='1'*16 else 'target_employee' if child==ctx.DELEGATION else 'related'
            return dict(Name='P522_'+name,InstanceID=key,Revision='A',IsFrozen=False,InstanceLocked=False)
        read.side_effect=target
        if selected=='package':
            args.update(expected_name='P522_parent')
    else:
        args = dict(ARGS,event_name='Load')
        if group==routes.security.PERMISSIONS:
            args.update(context=dict(permission_type=1))
    if selected=='package':
        args.pop('event_name')
        args.update(fields=FIELDS)
        query.side_effect=[member(0),member(0),member(0),member(1)]
    info = run(c.get_catalog_contract(**params,operation=op,maintenance=True,keyed=keyed,preflight=args))
    assert info['preflight']['status']=='checks_passed'
    send.assert_not_awaited()
    if selected=='package':
        out = run(c.update_catalog_maintenance(**params,**args))
        assert out['effect_verified']
    else:
        out = run(c.perform_catalog_maintenance_event(**params,**args,advanced=op=='advanced_event',key_format='path'))
    assert 'secret' not in str(out) and 'private' not in str(out)
    assert out['submission_state']=='acknowledged'
    send.assert_awaited_once()
    assert ' '.join(send.await_args.args)==path.replace('{key}',args.get('instance_id',''))
    body = send.await_args.kwargs['body']
    assert 'objectChanges' not in body and 'secondEvent' not in body
    if selected=='draft':
        assert body=={('firstEvent' if op=='advanced_event' else 'event'):dict(eventName='New')}
    elif selected=='collection_load':
        assert body['beforeEventData']['objectToChange']['instanceId']==args['instance_id']


@pytest.mark.parametrize('group',['EmployeeMaint','RoleMaint','AIServerMaint','ResourceMaint'])
def test_reject_changes(mocks,group):
    for fields in [dict(comments='test',objectChanges=dict(description='test')),
                   dict(FIELDS,permissions=[]),dict(FIELDS,changePackagesToRemove=[])]:
        assert run(c.update_catalog_maintenance(group,**ARGS,fields=fields,native_scope='package'))['submission_state']=='not_submitted'
    mocks[1].assert_not_awaited()


def test_no_retry(mocks):
    mocks[1].side_effect=['{"Success":true}']
    out = run(c.update_catalog_maintenance('EmployeeMaint',**ARGS,fields=FIELDS,native_scope='package'))
    assert out['submission_state']=='unknown' and not out['effect_verified']
    mocks[1].assert_awaited_once()


def test_child_frozen(mocks):
    args = sample(ctx.ROLE)
    args.pop('event_name')
    ctx.query_rows.return_value=[dict(ROW,IsFrozen='1')]
    mocks[0].side_effect=lambda entity,key,params:dict(InstanceID=key,Name='P522_parent' if key=='1'*16 else 'P522_related',
                                                      IsFrozen=False,InstanceLocked=False)
    out = run(c.update_catalog_maintenance(ctx.ROLE,**args,expected_name='P522_parent',fields=FIELDS,native_scope='package'))
    assert out['stage']=='before' and out['submission_state']=='not_submitted'
    mocks[1].assert_not_awaited()


def test_mcp(mocks):
    with review.prior.prev.session() as (_,invoke):
        from agent.llm_client import openai_tools
        rows,report=review.reconcile(review.prior.audit.Mapper(openai_tools))
        assert (len(rows),report['added'],report['native_remaining'])==(85,59,26)
        result=json.loads(invoke(review.EVENT,dict(entity='ResourceMaint',event_name='New',native_scope='draft')))
        assert result['submission_state']=='acknowledged'
        mocks[1].assert_awaited_once()


def test_remove(mocks):
    mocks[3].side_effect=[member(1),member(1),member(0)]
    fields = dict(comments='test',changePackagesToRemove=[FIELDS['changePackageToAssign']])
    out=run(c.update_catalog_maintenance('RoleMaint',**ARGS,fields=fields,native_scope='package',key_format='odata'))
    assert out['effect_verified']
    assert mocks[1].await_args.args==('PUT',"/api/RoleMaint('1111111111111111')")
    assert mocks[1].await_args.kwargs['body']['changePackagesToRemove']==fields['changePackagesToRemove']


def test_conflict_no_replay(mocks):
    mocks[1].side_effect=[json.dumps(dict(ObjectToChange=dict(Name='Item',InstanceID=ARGS['instance_id']),
                                          ObjectChanges=dict(Name='other')))]
    out=run(c.perform_catalog_maintenance_event('ResourceMaint','Load',native_scope='identity',**ARGS))
    assert out['submission_state']=='unknown' and out['readback_required']
    mocks[1].assert_awaited_once()


def test_stale_relationship(mocks):
    args=sample(ctx.ROLE)
    mocks[0].side_effect=lambda entity,key,params:dict(InstanceID=key,Name='P522_parent' if key=='1'*16 else 'P522_related')
    ctx.query_rows.side_effect=[[ROW],[dict(ROW,RowVersionCount='2')]]
    out=run(c.perform_catalog_maintenance_event(ctx.ROLE,advanced=True,native_scope='collection_load',**args))
    assert out['submission_state']=='not_submitted' and out['stage']=='recheck'
    mocks[1].assert_not_awaited()


def test_no_implicit_routes(mocks):
    for args in [dict(context={}),dict(fields={}),dict(second_event_name='Save'),dict(parameters=[])]:
        result=run(c.perform_catalog_maintenance_event('EmployeeRoleMaint','New',native_scope='draft',**args))
        assert result['submission_state']=='not_submitted'
    assert run(c.update_catalog_maintenance('RoleMaint',**ARGS,fields=FIELDS))['submission_state']=='not_submitted'
    mocks[1].assert_not_awaited()
