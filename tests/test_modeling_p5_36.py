import asyncio
from contextlib import nullcontext
import json
import time
from unittest.mock import AsyncMock

import httpx
import pytest

from scripts import validate_modeling_p5_36 as review
from tools import catalog_approved as ap, catalog_modeling as catalog

ID='1'*16
NAME='Example'
BASE='https://test.invalid/Modeling'


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR',str(tmp_path))
    monkeypatch.setattr(ap,'CAMSTAR_USERNAME',NAME)
    monkeypatch.setattr(ap.net,'CAMSTAR_BASE_URL',BASE)
    monkeypatch.setattr(ap.net,'get_headers',lambda:{'Authorization':'test'})

    def build(route,case='ok'):
        g,a,keyed=route
        method,path=ap.ROUTES[route]
        key=ID if keyed else None
        rev='A' if g=='ProcessTimerMaint' else None
        event=a in ('advanced','event')
        session=g=='SetSessionFilterTags'
        create=a=='create' and not session
        field='FilterTagsSession' if session else 'Description'
        row=dict(InstanceID=ID,Name=NAME,**{field:'old'})
        if rev:
            row.update(Revision=rev)
        if a in ('update','delete') and not session:
            row.update(IsFrozen=False,InstanceLocked=False)
        before=[] if create else [row]
        observed=dict(row)
        if not event:
            observed[field]='new'
        after=[] if a=='delete' else [observed]
        projected=[dict(Name=NAME,Description='new')] if create else after
        text={'type':'string'}
        props={'name':text,'description':text}
        body={'name':NAME,'description':'new'}
        if a=='delete':
            body=None
        elif session:
            props={'name':dict(text,readOnly=True),'filterTagsSession':text}
            body={'filterTagsSession':'new'}
        elif event:
            slot='firstEvent' if a=='advanced' else 'event'
            props={slot:dict(type='object',properties=dict(eventName=text))}
            body={slot:{'eventName':'Load'}}
        elif a=='native_update':
            if g in ap.SECURITY:
                props={'permissions':dict(type='array',items=text)}
                body={'permissions':['example']}
                if g=='V4_ServiceSecurity':
                    props['serviceName']=text
                    body['serviceName']=NAME
            else:
                props=dict(objectToChange=dict(type='object',properties=dict(name=text,instanceId=text,revision=text)),
                           objectChanges=dict(type='object',properties=dict(description=text)))
                body=dict(objectToChange=dict(name=NAME,instanceId=ID),objectChanges=dict(description='new'))
                if rev:
                    body['objectToChange']['revision']=rev
        elif g=='DataTransports':
            props.update(password=text,userName=text,transportType=dict(type='integer'))
            body.update(password='TEST_SECRET',userName='test',transportType=1)
        elif g=='ProcessLists':
            props.update(executionMode=dict(type='integer'),tasks=dict(type='array',items=text))
            props['tasks-Expanded']=props['tasks']
            body.update(executionMode=1,tasks=[],**{'tasks-Expanded':[]})
        op=dict(responses={'200':{}},parameters=[{'name':'key','in':'path','required':True,'schema':text}] if keyed else [])
        if event and keyed:
            del op['parameters'][0]['required']
        if body:
            root=dict(type='object',properties=props,required=['name'] if session else list(body))
            op.update(requestBody={'content':{'application/json':{'schema':root}}})
        observer={'ProcessTimerMaint':'ProcessTimers','SetSessionFilterTagMaint':'SetSessionFilterTags',
                  'RolePermissionsMaint':'RolePermissionses'}.get(g,g)
        cfg=dict(ticket='test',expires=int(time.time())+600,base_url=BASE,username=NAME,
                 route=method+' '+path,name=NAME,key=key,revision=rev,body=body,contract=ap.digest([op,{}]),
                 observer=observer,projection=[field],before=ap.digest(before),after=ap.digest(projected),
                 evidence='fixture',nonce='2'*64)
        if case=='expired':
            cfg['expires']=1
        if case=='route':
            cfg['route']='DELETE /api/Other/{key}'
        if case=='schema':
            cfg['contract']='0'*64
        token=ap.digest(cfg)
        (tmp_path/(token+'.json')).write_text(json.dumps(cfg),encoding='utf8')
        mock=AsyncMock()
        mock.cookies={}
        reply={'Success':True}
        if event:
            reply['objectChanges']=dict(name=NAME,instanceId=key,revision=rev)
        mock.request.return_value=httpx.Response(200,json=reply)
        mock.get.return_value=httpx.Response(404)
        if case=='timeout':
            mock.request.side_effect=httpx.ReadTimeout('TEST_SECRET')
        monkeypatch.setattr(ap.net,'client',lambda:nullcontext(mock))
        monkeypatch.setattr(ap.native,'read_operation_contract',AsyncMock(return_value=(op,{})))
        async def read(*args):
            if args[1].startswith('/api/Employees/'):
                return dict(InstanceID=ID,Name=NAME,CanLogin=True,IsFrozen=False,InstanceLocked=False)
            if case=='stale' and ap.net.read.await_count>1:
                return {'value':[{},{}]}
            return {'value':after if mock.request.await_count and case!='readback' else before}
        monkeypatch.setattr(ap.net,'read',AsyncMock(side_effect=read))
        args=dict(entity=g,approved_request=token)
        if a=='create':
            args['fields']={'name':NAME}
        else:
            args.update(expected_name=NAME,instance_id=key,expected_revision=rev)
            if event:
                args.update(event_name='Load',advanced=a=='advanced')
            elif a!='delete':
                args['fields']={}
        func=getattr(catalog,ap.TOOLS[a])
        return mock,args,func,cfg
    return build


@pytest.mark.parametrize('route',sorted(ap.ROUTES))
def test_request(setup,route):
    g,a,keyed=route
    mock,args,func,cfg=setup(route)
    operation={'event':'perform_event','advanced':'advanced_event','native_update':'update'}.get(a,a)
    preview=run(catalog.get_catalog_contract(g,operation,maintenance=a in ('event','advanced','native_update'),
                keyed=keyed,approved_request=args['approved_request']))
    assert preview['write_enabled'] and 'TEST_SECRET' not in str(preview)
    mock.request.assert_not_awaited()
    result=run(func(**args))
    assert result['submission_state']=='acknowledged' and 'TEST_SECRET' not in str(result)
    method,path=ap.ROUTES[route]
    assert mock.request.await_args.args==(method,BASE+path.format(key=ID))
    assert mock.request.await_args.kwargs.get('json')==cfg['body']
    assert run(func(**args))['submission_state']=='not_submitted'
    mock.request.assert_awaited_once()


@pytest.mark.parametrize('case',['route','schema','expired','stale','timeout','readback','wrong','mixed'])
def test_failure(setup,case):
    mock,args,func,_=setup(('DataTransports','update',True),case)
    if case=='wrong':
        args['instance_id']='2'*16
    if case=='mixed':
        args['fields']={'password':'TEST_SECRET'}
    result=run(func(**args))
    assert 'TEST_SECRET' not in str(result)
    if case in ('timeout','readback'):
        assert result['submission_state']=='unknown'
        run(func(**args))
        mock.request.assert_awaited_once()
    else:
        mock.request.assert_not_awaited()


def test_routes():
    from agent.llm_client import register_tools
    assert len(review.reconcile(review.prior.audit.Mapper(asyncio.run(register_tools()))))==50
    for g in ap.DELETE:
        assert 'error' in run(catalog.delete_catalog_item(g,ID,NAME))
