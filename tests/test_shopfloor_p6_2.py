import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.safety import evaluate_mutations, MutationCounts
from agent.tool_routing import select_tools
from core.tool_catalog import TOOL_POLICIES
from tools import component_defects as cd, container_quality, get_tool_func, quality_lot_scrap

CID, AID, PID, RID, TXN, HID = [str(i)*16 for i in range(1, 7)]
ARGS = dict(container_name='Parent', container_instance_id=CID, issue_actual_history_id=AID,
            product_name='Chip', product_revision='A', reason_code_name='Crack', defect_count=3,
            qty_inspected=1.5, detail_comment='Corner')


def test_registration_and_routing(monkeypatch):
    # A future module import with the same name must not shadow the registered function.
    monkeypatch.setattr(quality_lot_scrap, 'rework', quality_lot_scrap.lot_rework, raising=False)
    assert get_tool_func('rework') is container_quality.rework
    assert get_tool_func('component_defect') is cd.component_defect
    request = AsyncMock(return_value='mock')
    monkeypatch.setattr(container_quality, 'request_shopfloor', request)
    assert asyncio.run(get_tool_func('rework')('Parent', 'Repair')) == 'mock'
    assert request.await_args.args == ('POST', '/api/Rework')
    registry = asyncio.run(register_tools())
    for name in ('rework', 'component_defect'):
        assert TOOL_POLICIES[name].always_confirm and TOOL_POLICIES[name].effect == 'update'
        pending = [{'function': {'name': name, 'arguments': '{}'}}]
        assert evaluate_mutations(MutationCounts(), pending).requires_approval
        assert sum(t['function']['name'] == name for t in registry) == 1
    for prompt, visible in [('登记组件缺陷', True), ('查询组件缺陷原因', False)]:
        selected = select_tools(registry, [{'role':'user','content':prompt}])
        names = {t['function']['name'] for t in selected}
        assert ('component_defect' in names) is visible
        assert 'list_production_reasons' in names
        if visible:
            assert 'get_component_issue_history' in names


def call(**kw):
    return json.loads(asyncio.run(cd.component_defect(**(ARGS | kw))))


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(cd.prod, 'PLAN_DB', tmp_path/'plans.db')
    for check in ('ensure_no_unresolved_collection','ensure_no_unresolved_quality'):
        monkeypatch.setattr(cd.prod, check, lambda cid: None)
    state = {'calls': [], 'issue': {}, 'receipt': {}, 'echo': {}, 'queries': []}
    statuses = [({'Status':1,'Qty':4,'InstanceID':str(i)},CID) for i in range(2)]
    state['statuses'] = statuses
    monkeypatch.setattr(cd.prod, 'container_state', AsyncMock(side_effect=statuses))

    async def resolve(self, entity, ref, revisioned=True):
        assert (entity,revisioned) in [('Products',True),('ComponentDefectReasons',False)]
        return dict(ref, InstanceID=PID if revisioned else RID)
    monkeypatch.setattr(cd.ReadContext, 'resolve', resolve)

    async def query(sql):
        state['queries'].append(sql)
        if 'FROM IssueActualsHistory' in sql:
            assert all(key in sql for key in (CID,AID,PID))
            row = dict(IssueActualsHistoryId=AID, ToContainerId=CID, ProductId=PID, Qty='1',
                       TxnId=TXN, ReversalStatus='1', Removals='0')
            if len(state['queries']) == 2:
                row.update(state.get('change', {}))
            return [row | state['issue']]
        assert 'FROM HistoryMainline' in sql and state['marker'] in sql and CID in sql
        row = dict(HistoryMainlineId=HID, TxnId=TXN, ContainerId=CID, ContainerName='Parent',
                   TxnTypeName='ComponentDefect', TxnServiceName='ComponentDefect', TxnParentTypeName=None,
                   ReversalStatus=1, Comments=state['marker'])
        return [row | state['receipt']] * state.get('count',1)
    monkeypatch.setattr(cd.prod, 'query_rows', query)

    async def request(method, path, *, base_url, body, params, **kwargs):
        assert (method,path,base_url)==('POST','/api/ComponentDefect',cd.CAMSTAR_SHOPFLOOR_BASE_URL)
        state['calls'].append(params['execute'])
        assert not kwargs.get('retry_read_only')
        if params['execute']=='true':
            assert state['body']==body
            if state.get('timeout'):
                raise TimeoutError()
            kwargs['request_evidence']['http_status']=200
            return 'private response'
        state.update(body=body, marker=body['comments'])
        data = dict(Container={'Name':'Parent','InstanceId':CID}, Comments=state['marker'],
                    ProcessESignatures=True, ESigRequirement=None, AdditionalESigReqs=[],
                    IssueActualsHistory=[{'InstanceId':AID}],
                    ServiceDetails=[dict(ActualComponentIssue={'InstanceId':AID}, DefectCount='3',
                        ReasonCode={'Name':'Crack','InstanceId':RID}, Comment='Corner',
                        Product={'Name':'Chip','Revision':'A','InstanceId':PID})], QtyInspected='1.5')
        return json.dumps({'data':data | state['echo']})
    monkeypatch.setattr(cd, 'request', request)
    return state


def test_exact_component_and_marker(env):
    result = call()
    assert result['state']=='history_matched' and not result['detail_verified']
    assert result['txn_id']==TXN and result['history_mainline_id']==HID
    assert env['calls']==['false','true'] and 'private' not in str(result)
    assert env['body']==dict(container={'name':'Parent','instanceId':CID}, comments=result['receipt_marker'],
        qtyInspected=1.5, serviceDetails=[dict(actualComponentIssue={'instanceId':AID},
            reasonCode={'name':'Crack','instanceId':RID}, defectCount=3, comment='Corner',
            product={'name':'Chip','revision':'A','instanceId':PID})])


@pytest.mark.parametrize('invalid', [
    {'defect_count':v} for v in (True, 1.2, 0, -1, 2**31)
] + [{'qty_inspected':v} for v in (False, 0, float('nan'), float('inf'))]
  + [{'issue_actual_history_id':"1' or 1=1"}, {'container_instance_id':'0'*16},
     {'product_revision':' '}, {'reason_code_name':''}])
def test_invalid_input(env, invalid):
    assert call(**invalid)['state']=='not_submitted'
    assert not env['calls'] and not env['queries']


@pytest.mark.parametrize('issue', [{'ToContainerId':RID},{'ProductId':RID},{'IssueActualsHistoryId':PID},
                                   {'Removals':1},{'ReversalStatus':0},{'Qty':0}])
def test_issue_must_match(env, issue):
    env['issue']=issue
    assert call()['stage']=='issue' and not env['calls']


@pytest.mark.parametrize('echo', [{'ServiceDetails':[]},{'ESigRequirement':{'Name':'Required'}},
                                  {'ProcessESignatures':False},{'AdditionalESigReqs':[{}]},
                                  {'QtyInspected':2},{'@odata.nextLink':'private'},
                                  {'IssueActualsHistory':[{'InstanceId':CID}]}])
def test_preview_rejects(env, echo):
    env['echo']=echo
    assert call()['stage']=='preview' and env['calls']==['false']


def test_shifted_issue(env):
    env['change']={'Qty':'2'}
    assert call()['stage']=='recheck' and env['calls']==['false']


def test_changed_container(env):
    env['statuses'][1][0]['Qty']=3
    assert call()['stage']=='recheck' and env['calls']==['false']


def test_timeout_still_reads_history(env):
    env['timeout']=True
    assert call()['state']=='history_matched' and env['calls']==['false','true']


@pytest.mark.parametrize('changes', [{'timeout':True,'count':0}, {'count':2},
                                     {'receipt':{'TxnTypeName':'ContainerDefect'}},
                                     {'receipt':{'Comments':'different'}}, {'receipt':{'ReversalStatus':0}}])
def test_uncertain_no_replay(env, changes):
    env.update(changes)
    result=call()
    assert result['state']=='unknown' and result['submitted'] and not result['retry_allowed']
    assert result['receipt_marker']==env['marker'] and env['calls']==['false','true']
