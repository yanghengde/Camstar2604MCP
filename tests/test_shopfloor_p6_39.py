import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, catalog_modeling as catalog, history_view_transaction as view
from tools import shopfloor_transactions as tx, production_reporting as p
from tools.tool_discovery import get_shopfloor_transaction_context as context

KEY='1'*16
BEFORE=['TxnDate','ContainerName']
AFTER=BEFORE[::-1]


def run(task):
    return json.loads(asyncio.run(task))


@pytest.fixture(scope='module')
def registry():
    return asyncio.run(register_tools())


def test_discovery(registry):
    name='get_shopfloor_transaction_context'
    assert get_tool_func(name) and TOOL_POLICIES[name].effect=='read'
    assert TOOL_POLICIES['update_catalog_item'].always_confirm
    selected=select_tools(registry,[dict(role='user',content='Shopfloor MoveTxn 事务子类')])
    assert name in {t['function']['name'] for t in selected}
    assert len(tx.REVIEW)==52
    assert set(tx.TYPES)==set(tx.PRIMARY) and len(tx.TYPES)==249
    assert {r['分组'] for r in tx.records('shopfloor-primary-gaps.csv')}==tx.REVIEW.keys()-{'HistoryViewTxn'}


@pytest.mark.parametrize('name', sorted(tx.REVIEW))
def test_each_service(name,registry):
    names={t['function']['name'] for t in registry}
    row=tx.REVIEW[name]
    result=asyncio.run(tx.inspect(name,None,None,False,None,names))
    assert not result['submitted'] and not result['ready_for_execution']
    assert row['Swagger SHA256']==tx.PRIMARY[name]['Swagger SHA256']
    assert int(row['CDO'])==result['cdo_id']
    assert result['route']['primary_bound']==(name=='HistoryViewTxn')
    if row['处理方式'] in tx.BASES:
        assert set(row['业务入口'].split(' | '))=={item['service'] for item in result['children']}
        assert any(tx.route(c,names)['primary_bound'] for c in tx.TYPES if name in tx.lineage(c))
    elif row['业务入口']:
        assert result['route']['tools']==row['业务入口'].split()
    assert all(get_tool_func(t) for t in result['route']['tools'])


def test_chain():
    obj=run(context('BusinessProcessTxn','StartChangePkg'))
    assert obj['lineage'][:3]==['StartChangePkg','BPStartTxn','BusinessProcessTxn']
    assert obj['route']['primary_bound']
    assert 'error' in run(context('MoveTxn','StartChangePkg'))
    assert 'error' in run(context('../MoveTxn'))
    assert not tx.route('StartChangePkg',set())['tools']


def test_history(monkeypatch):
    row=dict(HistoryMainlineId='2'*16,TxnId=KEY,TxnType=tx.TYPES['Rework'][0],TxnTypeName='Rework',
             TxnServiceName='Rework',TxnParentTypeName=None,ContainerId='3'*16,ResourceId=None,
             FactoryId='4'*16,TxnDateGMT='2026',ReversalStatus=1,isFailed=1)
    sql=AsyncMock(return_value=[row])
    monkeypatch.setattr(p,'query_rows',sql)
    assert 'error' in run(context('MoveTxn',txn_id="' OR 1=1"))
    sql.assert_not_called()
    result=run(context('MoveTxn',txn_id=KEY))
    assert result['history']['rows']==[row] and not result['history']['verified_success']
    for invalid in ([],[row,row],[dict(row,TxnType=0)],[dict(row,TxnId='4'*16)],[row]*51):
        sql.return_value=invalid
        assert 'error' in run(context('MoveTxn',txn_id=KEY))


def test_contract(monkeypatch):
    name='ModifyProcessObject'
    model={'properties':{'processObjectDetails':{'$ref':'#/components/schemas/NamedSubentityRef'}}}
    data={'paths':{'/api/'+name:{'post':{'requestBody':{'content':{'application/json':{
        'schema':{'$ref':'#/components/schemas/'+name}}}}}}},'components':{'schemas':{name:model}}}
    response=Mock(content=b'changed')
    response.json.return_value=data
    get=AsyncMock(return_value=response)
    monkeypatch.setattr(tx,'get_client',lambda:Mock(get=get))
    monkeypatch.setattr(tx,'get_headers',dict)
    out=run(context(name,live_contract=True,fields=['processObjectDetails','missing']))
    assert not out['contract']['matches_snapshot']
    assert not out['contract']['fields']['missing']['present']
    assert out['contract']['fields']['processObjectDetails']['type'].endswith('NamedSubentityRef')
    assert 'error' in run(context(name,live_contract=True,fields=['a/b']))
    get.assert_awaited_once()


@pytest.fixture
def site(monkeypatch):
    fields={'histViewHistMainlineDtl':{'uiFields':AFTER}}
    schemas=json.loads((tx.DOCS/'shopfloor-p6-39-contract.json').read_bytes())
    op={'requestBody':{'content':{'application/json':{'schema':{'$ref':'#/components/schemas/HistoryViewEntity'}}}}}
    modeling=('PUT','/api/HistoryViews/{key}',op,schemas)
    monkeypatch.setattr(catalog,'_contract',AsyncMock(return_value=modeling))
    monkeypatch.setattr(catalog,'_check_catalog_references',AsyncMock())
    monkeypatch.setattr(catalog,'_target',AsyncMock(return_value=dict(InstanceID=KEY,Name='View')))
    async def details(*args):
        return dict(HistViewHistMainlineDtl=dict(UIFields=site['columns']))
    monkeypatch.setattr(catalog,'_expand_catalog_details',details)
    monkeypatch.setattr(view,'native_contract',AsyncMock(return_value=(schemas['HistoryViewTxn'],schemas)))
    async def post(method,path,body,params,**kw):
        assert (method,path,params)==('POST','/api/HistoryViewTxn',{'execute':'true'})
        assert body['historyView']==dict(name='View',instanceId=KEY)
        assert body['historyMainlineFields']==AFTER
        site['columns']=AFTER
        return json.dumps(dict(Comments=body['comments']))
    site=dict(columns=BEFORE,post=AsyncMock(side_effect=post),fields=fields)
    monkeypatch.setattr(view,'request',site['post'])
    return site


def update(site,original=BEFORE):
    return run(catalog.update_catalog_item('HistoryViews',KEY,'View',site['fields'],
               history_view_path='HistoryViewTxn',original_ui_fields=original))


def test_reorder(site):
    result=update(site)
    assert result.get('state')=='response_and_readback_matched',result
    assert 'error' in update(site)
    site['post'].assert_awaited_once()


def test_ambiguous(site):
    site['post'].side_effect=TimeoutError()
    result=update(site)
    assert result['state']=='unknown' and not result['retry_allowed']
    site['post'].assert_awaited_once()


@pytest.mark.parametrize('original',[AFTER,['a','a'],['x','y'],[],None])
def test_blocked(site,original):
    assert 'error' in update(site,original)
    site['post'].assert_not_called()
