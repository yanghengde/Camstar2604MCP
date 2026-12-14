import asyncio
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from scripts import validate_modeling_p5_33 as review
from tests.test_modeling_p5_22 import contract
from tools import catalog_bound_load as b, catalog_modeling as c

KEY='1'*16
PID='2'*16
NAME='Self'
ROW=dict(ManagerId=KEY,ParentId=PID,ParentName=NAME,ParentToken='1',ManagerToken='2')


def run(coro):
    return json.loads(asyncio.run(coro))


def wire(svc,method,path):
    op,root,schemas=contract(svc,method,path)
    text=dict(type='string')
    if svc.name==b.SESSION:
        schemas[svc.name]['properties']['objectToChange']={'$ref':'#/components/schemas/NamedObjectRef'}
    else:
        schemas[svc.name]['properties']['objectWithWIPMsg']={'$ref':'#/components/schemas/BaseObjectRef'}
        for typ in ('BaseObjectRef','SubentityRef'):
            schemas[typ]['properties']['cdoTypeName']=text
    return op,root,schemas


@pytest.fixture
def io(monkeypatch):
    monkeypatch.setattr(b,'CAMSTAR_QUERY_BASE_URL','https://example.invalid/Query')
    monkeypatch.setattr(b.http_client,'CAMSTAR_USERNAME',NAME)
    monkeypatch.setattr(b.http_client,'get_headers',lambda:{'Authorization':'Bearer mock'})
    client=SimpleNamespace(cookies={})
    monkeypatch.setattr(b.net,'client',lambda:nullcontext(client))
    monkeypatch.setattr(b.net,'locate',AsyncMock(return_value=KEY))
    async def read(client,path,params):
        return dict(InstanceID=path.split('/')[-1],Name=NAME,CanLogin=True,InstanceLocked=False,IsFrozen=False)
    monkeypatch.setattr(b.net,'read',AsyncMock(side_effect=read))
    monkeypatch.setattr(b,'query_rows',AsyncMock(return_value=[ROW]))
    monkeypatch.setattr(c.native,'_contract',AsyncMock(side_effect=wire))
    async def submit(method,path,**kw):
        assert b.http_client.get_client() is client
        kw['request_evidence']['http_status']=200
        body=kw['body']
        data=body.get('data',body.get('beforeEventData'))
        return json.dumps(dict(data,objectChanges=dict(Password='private')))
    send=AsyncMock(side_effect=submit)
    monkeypatch.setattr(c.native,'request',send)
    return send


def args(entity):
    data=dict(event_name='Load',instance_id=KEY,expected_name=NAME)
    if entity:
        data['context']=dict(parent_entity=entity,parent_id=PID)
    return data


@pytest.mark.parametrize('entity',[None,*b.PARENTS])
@pytest.mark.parametrize('advanced',[True,False])
@pytest.mark.parametrize('fmt',['odata','path'])
def test_bound_load(io,entity,advanced,fmt):
    group=b.WIP if entity else b.SESSION
    params=dict(entity=group,native_scope='bound_load',key_format=fmt)
    info=run(c.get_catalog_contract(**params,operation='advanced_event' if advanced else 'perform_event',
                                    maintenance=True,preflight=args(entity)))
    assert info['preflight']['status']=='checks_passed'
    io.assert_not_awaited()
    result=run(c.perform_catalog_maintenance_event(**params,advanced=advanced,**args(entity)))
    assert result['submission_state']=='acknowledged' and result['identity_readback_verified']
    assert 'private' not in str(result) and KEY not in str(result)
    io.assert_awaited_once()
    target='/'+KEY if fmt=='path' else "('"+KEY+"')"
    assert io.await_args.args==('POST','/api/'+group+target+('/AdvancedPerformEvent' if advanced else '/PerformEvent'))
    body=io.await_args.kwargs['body']
    data=body['beforeEventData' if advanced else 'data']
    assert body['firstEvent' if advanced else 'event']==dict(eventName='Load')
    assert len(body)==2 and data['objectToChange']['instanceId']==KEY
    if entity:
        assert data['objectToChange']['parent']==data['objectWithWIPMsg']==dict(instanceId=PID,cdoTypeName=b.PARENTS[entity][1])
    else:
        assert data==dict(objectToChange=dict(instanceId=KEY,name=NAME))


@pytest.mark.parametrize('problem',['login','alias','parent','stale','duplicate','context','action','cookie','denied'])
def test_block(io,problem):
    session=problem in ('login','alias','cookie','denied')
    data=args(None if session else 'Operations')
    if problem=='login':
        data.update(expected_name='Other')
    elif problem=='alias':
        b.net.locate.side_effect=[KEY,PID]
    elif problem=='parent':
        b.query_rows.return_value=[dict(ROW,ParentId=KEY)]
    elif problem=='stale':
        b.query_rows.side_effect=[[ROW],[dict(ROW,ParentToken=2)]]
    elif problem=='duplicate':
        b.query_rows.return_value=[ROW,ROW]
    elif problem=='context':
        data['context']['wipMsgType']=1
    elif problem=='action':
        data['event_name']='Execute'
    elif problem=='cookie':
        b.net.client().enter_result.cookies.update(session='mock')
    elif problem=='denied':
        b.net.read.side_effect=ValueError('private')
    out=run(c.perform_catalog_maintenance_event(b.SESSION if session else b.WIP,native_scope='bound_load',**data))
    assert out['submission_state']=='not_submitted' and 'private' not in str(out)
    io.assert_not_awaited()


@pytest.mark.parametrize('problem',['timeout','mismatch','changed','empty'])
def test_unknown(io,problem):
    if problem=='timeout':
        io.side_effect=TimeoutError('private')
    elif problem=='changed':
        b.query_rows.side_effect=[[ROW],[ROW],[]]
    else:
        async def send(method,path,**kw):
            kw['request_evidence']['http_status']=200
            return '{}' if problem=='empty' else json.dumps(dict(kw['body']['data'],wipMsgType=2))
        io.side_effect=send
    out=run(c.perform_catalog_maintenance_event(b.WIP,native_scope='bound_load',**args('Operations')))
    assert out['submission_state']=='unknown' and out['readback_required']
    io.assert_awaited_once()


def test_registered(io):
    with review.prior.prev.session() as (_,invoke):
        from agent.llm_client import openai_tools
        rows,report=review.reconcile(review.prior.audit.Mapper(openai_tools))
        assert (len(rows),report['added'],report['native_remaining'])==(26,4,22)
        out=json.loads(invoke(review.previous.EVENT,dict(entity=b.SESSION,native_scope='bound_load',**args(None))))
        assert out['submission_state']=='acknowledged'
        io.assert_awaited_once()
