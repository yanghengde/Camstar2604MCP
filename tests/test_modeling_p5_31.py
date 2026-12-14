import asyncio
from contextlib import nullcontext
import json
from unittest.mock import AsyncMock

import pytest
from tests.test_catalog_deletion import OP,ID,NAME,ABSENT,run
from tools import catalog_modeling as c,catalog_guarded_delete as d
from scripts import validate_modeling_p5_31 as review

ROR='1'*16


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setattr(d,'CAMSTAR_BASE_URL','https://test.invalid/Modeling')
    monkeypatch.setattr(d,'CAMSTAR_QUERY_BASE_URL','https://test.invalid/Query')
    monkeypatch.setattr(d.net,'client',lambda:nullcontext(object()))
    monkeypatch.setattr(d.native,'read_operation_contract',AsyncMock(return_value=(OP,{})))
    def setup(g):
        rev='A' if g in d.VERSIONED else None
        config=dict(base_url=d.CAMSTAR_BASE_URL,query_url=d.CAMSTAR_QUERY_BASE_URL,entity=g,
                    instance_id=ID,name=NAME,revision=rev,change_count=1)
        monkeypatch.setenv('CAMSTAR_DELETE_TARGET',json.dumps(config))
        data=dict(InstanceID=ID,Name=NAME,IsFrozen=False,InstanceLocked=False,Revision=rev,IsRevOfRcd=False)
        row=dict(TargetId=ID,TargetName=NAME,ChangeCount='1',IsFrozen='false',CurrentId=ROR,CurrentRevision='B',
                 TargetRevision=rev,BaseToken='2',**{'N'+str(i):'0' for i in range(len(d.references(g)))})
        async def read(client,path,params):
            if path.endswith('/'+ROR):
                return dict(data,InstanceID=ROR,IsRevOfRcd=True,Revision='B')
            if path.endswith('/'+ID):
                return data
            assert "Name eq 'A''B'" in params['$filter']
            return dict(value=[] if send.await_count else [data])
        async def sql(query):
            return [] if send.await_count else [row]
        async def request(method,path,**kw):
            assert path=='/api/'+g+'/'+ID
            if method=='DELETE':
                kw['request_evidence'].update(http_status=200)
                return '{"Success":true}'
            return ABSENT
        send=AsyncMock(side_effect=request)
        monkeypatch.setattr(d.net,'read',AsyncMock(side_effect=read))
        monkeypatch.setattr(d,'query_rows',AsyncMock(side_effect=sql))
        monkeypatch.setattr(d.native,'request',send)
        return rev,data,row,send
    return setup


@pytest.mark.parametrize('g',sorted(d.ENTITIES))
def test_delete(mock,g):
    rev,_,_,send=mock(g)
    info=run(c.get_catalog_contract(g,'delete'))
    assert info['write_enabled'] and info['expected_revision_required']==bool(rev)
    impact=run(c.get_catalog_item(g,name=NAME,instance_id=ID,revision=rev,view='deletion_impact'))
    assert impact['decision']=='no_findings_in_scope'
    send.assert_not_awaited()
    out=run(c.delete_catalog_item(g,ID,NAME,rev))
    assert out['submission_state']=='acknowledged' and out['current_revision_verified']==bool(rev)
    assert [x.args[0] for x in send.await_args_list]==['DELETE','GET']
    assert 'CDOFields' in d.sql(g,ID) and g[:-1] in d.sql(g,ID)


@pytest.mark.parametrize('g',sorted(d.ENTITIES))
def test_dependency(mock,g):
    rev,_,row,send=mock(g)
    row['N'+str(len(d.references(g))-1)]=1
    out=run(c.delete_catalog_item(g,ID,NAME,rev))
    assert out['decision']=='blocked'
    send.assert_not_awaited()


@pytest.mark.parametrize('case',['missing','wrong_profile','current','change','lock','frozen','wrong_revision','unknown_type'])
def test_reject(mock,case,monkeypatch):
    g='SampleTests'
    rev,data,row,send=mock(g)
    if case=='missing':
        monkeypatch.delenv('CAMSTAR_DELETE_TARGET')
    elif case=='wrong_profile':
        monkeypatch.setenv('CAMSTAR_DELETE_TARGET','{}')
    elif case=='current':
        data.update(IsRevOfRcd=True)
        row.update(CurrentId=ID,CurrentRevision=rev)
    elif case=='change':
        d.query_rows.side_effect=[[row],[dict(row,ChangeCount=2)]]
    elif case=='lock':
        data.update(InstanceLocked=True)
    elif case=='frozen':
        data.update(IsFrozen=True)
        row.update(IsFrozen=True)
    elif case=='wrong_revision':
        rev='Z'
    else:
        d.query_rows.side_effect=[[]]
    assert run(c.delete_catalog_item(g,ID,NAME,rev))['submission_state']=='not_submitted'
    send.assert_not_awaited()


@pytest.mark.parametrize('case',['timeout','ambiguous','still_present','ror_changed'])
def test_unknown(mock,case):
    rev,_,row,send=mock('SamplingPlans')
    if case=='timeout':
        send.side_effect=TimeoutError('private')
    elif case=='ambiguous':
        async def reject(*args,**kwargs):
            kwargs['request_evidence'].update(http_status=200)
            return '{"Success":false,"Password":"private"}'
        send.side_effect=reject
    elif case=='still_present':
        d.query_rows.side_effect=[[row],[row],[row]]
    else:
        read=d.net.read.side_effect
        async def changed(client,path,params):
            if path.endswith(ROR) and send.await_count:
                return {}
            return await read(client,path,params)
        d.net.read.side_effect=changed
    out=run(c.delete_catalog_item('SamplingPlans',ID,NAME,rev))
    assert out['submission_state']=='unknown' and 'private' not in str(out)
    assert sum(x.args[0]=='DELETE' for x in send.await_args_list)==1


def test_inventory():
    from agent.llm_client import register_tools
    rows,report=review.reconcile(review.prior.audit.Mapper(asyncio.run(register_tools())))
    assert (len(rows),report['added'],report['delete_remaining'])==(40,15,25)
    assert (report['covered'],report['remaining'])==(3753,83)
