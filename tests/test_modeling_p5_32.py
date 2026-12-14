import asyncio
from contextlib import nullcontext
import json
from unittest.mock import AsyncMock

import pytest
from tools import catalog_modeling as c, catalog_typed_base as t
from scripts import validate_modeling_p5_32 as review

ID='1'*16
NEW='2'*16
NAME='Example'
FIELDS=dict(description='after')


def run(coro):
    return json.loads(asyncio.run(coro))


def contract(g,method,path):
    model={'NamedDataObjectEntitySubEntities':'NamedDataObject','RevisionedObjectEntitySubEntities':'RevisionedObject'}.get(g,g[:-1])+'Entity'
    ref=lambda k:{'$ref':t.PREFIX+k}
    text=dict(type='string')
    named=dict(name=text,instanceId=text,cdoTypeName=text)
    flag=dict(type='boolean')
    versioned=g in t.REVISE or g=='MaintenanceReqs'
    props=dict(name=text,description=text,notes=text,objectToChange=ref('RevisionedObjectRef' if versioned else 'NamedObjectRef'))
    required=['name']
    if versioned:
        props.update(revision=text,isRevOfRcd=flag)
        required.append('revision')
    if g=='MaintenanceReqs':
        props.update(maintenanceReason=ref('NamedObjectRef'))
        required.append('maintenanceReason')
    if g=='ProcessLists':
        props['executionMode']=dict(type='integer')
        required.append('executionMode')
        for k,suffix in [('tasks',''),('tasks-Expanded','ExpandedListItem')]:
            props[k]=dict(type='array',items=ref('ProcessItemChanges'+suffix))
            required.append(k)
    schemas={model:dict(type='object',properties=props,required=required),
             'NamedObjectRef':dict(type='object',properties=named),
             'RevisionedObjectRef':dict(type='object',properties=dict(named,revision=text,useROR=flag))}
    schemas.update(ProcessItemChanges=dict(type='object'),ProcessItemChangesExpandedListItem=dict(type='object'))
    params=[{'name':'key','in':'path','required':True,'schema':text}] if method=='PUT' else []
    return dict(parameters=params,responses={'200':{}},
                requestBody=dict(content={'application/json':dict(schema=ref(model))})),schemas


@pytest.fixture
def io(monkeypatch):
    monkeypatch.setattr(t,'CAMSTAR_QUERY_BASE_URL','https://example.invalid/Query')
    monkeypatch.setattr(t.net,'client',lambda:nullcontext(object()))
    monkeypatch.setattr(t.native,'read_operation_contract',AsyncMock(side_effect=contract))
    async def submit(method,path,**kw):
        kw['request_evidence']['http_status']=200
        return '{"Success":true}'
    send=AsyncMock(side_effect=submit)
    monkeypatch.setattr(t.native,'request',send)
    def setup(child,revise=False):
        async def read(client,path,params):
            if path=='/api/'+child:
                rows=[dict(InstanceID=ID,Name=NAME,Revision='A',IsRevOfRcd=True)]
                if send.await_count:
                    rows.append(dict(InstanceID=NEW,Name=NAME,Revision='B',IsRevOfRcd=False))
                return dict(value=rows)
            key=path.split('/')[-1]
            changed=send.await_count and (not revise or key==NEW)
            return dict(InstanceID=key,Name=NAME,IsFrozen=False,InstanceLocked=False,Description='after' if changed else 'before',
                        Tasks=[],ExecutionMode=1,Notes=None,Revision='A' if key==ID else 'B',IsRevOfRcd=key==ID)
        async def query(sql):
            key=NEW if NEW in sql else ID
            return [dict(TargetId=key,TargetName=NAME,CDOName=child[:-1],ChangeCount=2 if send.await_count and not revise else 1,
                         IsFrozen=False,CurrentId=ID,VersionCount=2 if send.await_count and revise else 1,Rev='A' if key==ID else 'B',ReasonName='Reason',ReasonId='3'*16,Status=1,ExecutionMode=1,**dict.fromkeys(t.DATE_FIELDS))]
        monkeypatch.setattr(t.net,'read',AsyncMock(side_effect=read))
        monkeypatch.setattr(t.net,'locate',AsyncMock(side_effect=lambda client,path,name:'3'*16 if name=='Reason' else ID))
        monkeypatch.setattr(t,'query_rows',AsyncMock(side_effect=query))
        return send
    return setup


@pytest.mark.parametrize('base,child',[(b,k) for b,options in t.CHILDREN.items() for k in options])
def test_update(io,base,child):
    send=io(child)
    args=dict(instance_id=ID,expected_name=NAME,fields=FIELDS)
    if child in t.VERSIONED:
        args['expected_revision']='A'
    info=run(c.get_catalog_contract(base,'update',typed_base=True,concrete_entity=child,preflight=args))
    assert info['preflight']['status']=='checks_passed'
    send.assert_not_awaited()
    result=run(c.update_catalog_item(base,typed_base=True,concrete_entity=child,**args))
    assert result['submission_state']=='acknowledged'
    send.assert_awaited_once()
    assert send.await_args.args==('PUT',f'/api/{base}/{ID}')
    body=send.await_args.kwargs['body']
    assert body['objectToChange']['cdoTypeName']==child[:-1]
    if child=='DateReqs':
        assert body['maintenanceReason']==dict(name='Reason',instanceId='3'*16)


@pytest.mark.parametrize('base',sorted(t.REVISE))
def test_revision(io,base):
    child=t.CHILDREN[base][0]
    send=io(child,True)
    out=run(c.revise_catalog_item(base,'create_revision',NAME,'B',ID,'A',FIELDS,concrete_entity=child,typed_base=True))
    assert out['instance_id']==NEW and out['revision_verified']
    send.assert_awaited_once()
    assert send.await_args.args==('PATCH','/api/'+base)
    body=send.await_args.kwargs['body']
    assert body['isRevOfRcd'] is False and body['objectToChange']['revision']=='A'


@pytest.mark.parametrize('case',['wrong_type','stale','missing','target','secret','no_child','invalid','timeout','no_match'])
def test_closed(io,case):
    child='PriorityCodes'
    send=io(child)
    args=dict(typed_base=True,concrete_entity=child,fields=FIELDS)
    if case=='wrong_type':
        io('BonusReasons')
    elif case=='stale':
        t.net.locate.side_effect=[ID,NEW]
    elif case=='missing':
        t.query_rows.side_effect=[[]]
    elif case=='target':
        args['fields']=dict(objectToChange={})
    elif case=='secret':
        args['password_secret']='private'
    elif case=='no_child':
        args.pop('concrete_entity')
    elif case=='invalid':
        args['concrete_entity']='Employees'
    elif case=='timeout':
        send.side_effect=TimeoutError('private')
    elif case=='no_match':
        t.net.locate.side_effect=[ID,ID,NEW]
    result=run(c.update_catalog_item('UserCodeWithWMs',ID,NAME,**args))
    assert 'private' not in str(result)
    if case in ('timeout','no_match'):
        assert result['submission_state']=='unknown'
        send.assert_awaited_once()
    else:
        assert result['submission_state']=='not_submitted'
        send.assert_not_awaited()


def test_registry(io):
    send=io('PriorityCodes')
    with review.prior.prev.session() as (_,invoke):
        from agent.llm_client import openai_tools
        rows,report=review.reconcile(review.prior.audit.Mapper(openai_tools))
        assert (len(rows),report['added'],report['remaining'])==(32,12,71)
        out=json.loads(invoke('update_catalog_item',dict(entity='UserCodeWithWMs',concrete_entity='PriorityCodes',
                            instance_id=ID,expected_name=NAME,fields=FIELDS,typed_base=True)))
        assert out['submission_state']=='acknowledged'
        send.assert_awaited_once()
