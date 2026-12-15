import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, Mock

import pytest

from tools import shopfloor_request as req, shopfloor_transactions as tx
from tools.tool_discovery import get_shopfloor_transaction_context as context

SCHEMAS=json.loads((tx.DOCS/'shopfloor-p6-40-contract.json').read_bytes())['models']
SERVICES=sorted(tx.REVIEW.keys()-{'HistoryViewTxn'})
KEY='1'*16


def required(service):
    root=SCHEMAS[service]
    result={}
    for k in root.get('required',[]):
        prop=root['properties'][k]
        value={'instanceId':KEY}
        result[k]={'array':[value],'integer':1}.get(prop.get('type'),value)
    return result


def fake(monkeypatch, service):
    model={'$ref':'#/components/schemas/'+service}
    op={'requestBody':{'content':{'application/json':{'schema':model}}},
        'parameters':[dict(name='selectionValuesExpression',**{'in':'query'})]}
    path='/api/'+service
    doc={'paths':{path:{'post':op},path+'/RequestSelectionValues':{'post':op}},
         'components':{'schemas':SCHEMAS}}
    response=Mock(content=b'audited')
    response.json.return_value=doc
    monkeypatch.setitem(tx.PRIMARY[service],'Swagger SHA256',hashlib.sha256(response.content).hexdigest())
    monkeypatch.setattr(tx,'get_headers',dict)
    monkeypatch.setattr(tx,'get_client',lambda:Mock(get=AsyncMock(return_value=response)))
    post=AsyncMock()
    monkeypatch.setattr(req,'request',post)
    return post


@pytest.mark.parametrize('service',SERVICES)
def test_models(monkeypatch,service):
    post=fake(monkeypatch,service)
    draft=dict(required(service),comments='LOCAL_ONLY')
    out=json.loads(asyncio.run(context(service,request_draft=draft)))
    assert out['contract']['draft']['shape_checked'],out
    assert not out['submitted'] and 'LOCAL_ONLY' not in json.dumps(out)
    with pytest.raises(ValueError):
        req.check_draft(service,dict(draft,unexpected=True),SCHEMAS)
    if SCHEMAS[service].get('required'):
        with pytest.raises(ValueError):
            req.check_draft(service,{},SCHEMAS)
    post.assert_not_awaited()


@pytest.mark.parametrize('service', sorted(req.SELECTIONS))
def test_native_candidate(monkeypatch,service):
    post=fake(monkeypatch,service)
    field,mode,ref=req.SELECTIONS[service]
    post.return_value=json.dumps({field:dict(SelectionValuesEx=[dict(Name='A',InstanceId=KEY)],
                                           RowCount=1,RecordCount=1)})
    out=json.loads(asyncio.run(context(service,request_draft=dict(required(service),comments='LOCAL_ONLY'),
                                       include_candidates=True,selection_container_id=KEY if service=='ActivityTxn' else None)))
    assert out['contract']['selection']['candidates']==[dict(name='A',instance_id=KEY)],out
    assert post.await_count==1
    assert post.call_args.args==('POST','/api/'+service+'/RequestSelectionValues')
    assert post.call_args.kwargs['body']==({'container':{'instanceId':KEY}} if service=='ActivityTxn' else {})
    assert post.call_args.kwargs['params']=={'selectionValuesExpression':field}


def test_all_selection_routes():
    bound={r['分组'] for r in tx.OPS if r['类别']=='候选值' and r['代表入口及执行链']}
    assert set(SERVICES)<=bound
    assert len(req.SELECTIONS)==43
    assert len(set(SERVICES)-req.SELECTIONS.keys())==8


@pytest.mark.parametrize('draft',[{'container':{}},{'container':{'instanceId':'bad'}},
                                 {'container':{'name':'C'},'Container':{'name':'C'}}])
def test_reference(draft):
    with pytest.raises(ValueError):
        req.check_draft('MoveTxn',draft,SCHEMAS)


def test_mismatch(monkeypatch):
    post=fake(monkeypatch,'MoveTxn')
    monkeypatch.setitem(tx.PRIMARY['MoveTxn'],'Swagger SHA256','changed')
    assert 'error' in json.loads(asyncio.run(context('MoveTxn',include_candidates=True)))
    post.assert_not_awaited()


def test_partial(monkeypatch):
    post=fake(monkeypatch,'MoveTxn')
    post.return_value=json.dumps(dict(Container=dict(SelectionValuesEx=[],RowCount=0,RecordCount=1)))
    assert 'error' in json.loads(asyncio.run(context('MoveTxn',include_candidates=True)))


def test_specialized(monkeypatch):
    post=fake(monkeypatch,'AssignPermissions')
    assert 'error' in json.loads(asyncio.run(context('AssignPermissions',include_candidates=True)))
    post.assert_not_awaited()


@pytest.mark.parametrize('service',sorted(req.SPECIAL))
def test_reuse_existing(monkeypatch,service):
    from tools import quality,resource_operations as resources
    post=fake(monkeypatch,service)
    inputs={k:KEY if k.endswith('_id') else 'Object' for k in req.SPECIAL[service]}
    call=AsyncMock(return_value=json.dumps(dict(complete=True,decision_context=dict(approval_authorized=False))))
    if service=='AssignPermissions':
        monkeypatch.setattr(resources,'get_page_role_permissions',call)
    elif service in ('SignatureApproval','PLMApprovePackage'):
        monkeypatch.setattr(resources,'get_change_package_context',call)
    else:
        monkeypatch.setattr(quality,'get_quality_transaction_candidates',call)
    out=json.loads(asyncio.run(context(service,include_candidates=True,selection_context=inputs)))
    assert 'selection' in out['contract'] and not out['submitted']
    call.assert_awaited_once()
    if service in ('SignatureApproval','PLMApprovePackage'):
        assert call.call_args.kwargs['decision_source']==('plm' if service=='PLMApprovePackage' else 'signature')
    bad=json.loads(asyncio.run(context(service,include_candidates=True,selection_context=dict(inputs,action='approve'))))
    assert 'error' in bad
    call.assert_awaited_once()
    post.assert_not_awaited()


def test_activity_needs_container(monkeypatch):
    post=fake(monkeypatch,'ActivityTxn')
    out=json.loads(asyncio.run(context('ActivityTxn',include_candidates=True)))
    assert 'selection_container_id' in out['error']
    post.assert_not_awaited()


@pytest.mark.parametrize('service,field',[('ContainerTxn','Container'),('MfgOrderTxn','MfgOrder')])
def test_large_query(monkeypatch,service,field):
    post=fake(monkeypatch,service)
    rows=[{field:f'N{i}','InstanceId':f'{i+1:016x}'} for i in range(255)]
    post.return_value=json.dumps({field:dict(SelectionValuesEx=rows,RecordCount=255,RowCount=255)})
    out=json.loads(asyncio.run(context(service,include_candidates=True,candidate_offset=250)))
    page=out['contract']['selection']
    assert len(page['candidates'])==5 and page['next_offset'] is None and page['total']==255
    assert page['candidates'][0]['name']=='N250'
    rows[0]=rows[-1]
    post.return_value=json.dumps({field:dict(SelectionValuesEx=rows,RecordCount=255,RowCount=255)})
    assert 'error' in json.loads(asyncio.run(context(service,include_candidates=True,candidate_offset=250)))


@pytest.mark.parametrize('parent,child,expected',[
    ('ChangeMgtTxn','CloseCPStatus',dict(action='close')),
    ('ContainersTxn','Closes',dict(action='close')),
    ('ActivityTxn','ActivityComplete',dict(action='complete')),
    ('ContainerTxn','DBClose',dict(action='close',engine='hpe_exclusive')),
    ('JobTxn','JobCreate',dict(action='create')),
])
def test_bind_entry(parent,child,expected):
    out=json.loads(asyncio.run(context(parent,concrete_service=child)))
    assert out['entry']['fixed_arguments']==expected,out
    assert not out['entry']['executed']
    assert out['entry']['required_inputs']
    assert out['entry']['tool']==out['route']['tools'][0]


def test_offline_every_model(monkeypatch):
    monkeypatch.setattr(tx,'get_client',lambda:pytest.fail('unexpected HTTP'))
    assert len(SERVICES)==51
    for name in SERVICES:
        result=tx.snapshot_contract(name,[],required(name))
        assert result['draft']['shape_checked'] and result['live_verified'] is False
    result=json.loads(asyncio.run(context('ContainerTxn',offline=True,fields=['container'])))
    assert result['contract']['fields']['container']['required']
    for options in [dict(include_candidates=True),dict(live_contract=True),dict(txn_id=KEY)]:
        assert 'error' in json.loads(asyncio.run(context('MoveTxn',offline=True,**options)))


def test_no_automatic_fallback(monkeypatch):
    import httpx
    monkeypatch.setattr(tx,'get_headers',dict)
    monkeypatch.setattr(tx,'get_client',lambda:Mock(get=AsyncMock(side_effect=httpx.ReadTimeout('timeout'))))
    result=json.loads(asyncio.run(context('MoveTxn',request_draft=required('MoveTxn'))))
    assert 'offline=true' in result['error'] and 'contract' not in result
