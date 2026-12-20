import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from agent.tool_routing import select_tools
from tools import quality as q, quality_plans as p
from tools.quality_inspection_event_rejection import ncr_factory_proof

CID, RID, FID, TXN = [str(i).zfill(16) for i in range(1, 5)]


@pytest.mark.parametrize('message,tool', [
    ('列出所有的缺陷信息', 'list_quality_issues'),
    ('把不合格品的信息列出来', 'list_quality_issues'),
    ('你创建一个不合格的原因代码', 'create_catalog_item'),
    ('在容器上登记一个NCR，自动补齐基础数据', 'create_factory_modeling_object'),
])
def test_routing(message, tool):
    tools = [dict(function=dict(name=tool))]
    assert select_tools(tools, [dict(role='user', content=message)]) == tools


def test_independent_pages(monkeypatch):
    rows = AsyncMock(side_effect=[[dict(ContainerDefectHistoryDetailId=CID),
                                  dict(ContainerDefectHistoryDetailId=RID)],
                                 ValueError('unavailable'), [], []])
    monkeypatch.setattr(q, 'sql_rows', rows)
    data = json.loads(asyncio.run(q.list_quality_issues(limit=1)))
    assert data['failed_sources'] == ['ncr']
    assert data['more_sources'] == ['defects']
    assert data['sources']['defects']['next_offset'] == 1
    assert data['sources']['rejects']['rows'] == []


def test_factory(monkeypatch):
    monkeypatch.setattr(q,'sql_rows',AsyncMock(side_effect=[[],[dict(FactoryId=FID,FactoryName='F')]]))
    with pytest.raises(ValueError,match='factory_name'):
        asyncio.run(p.ncr_factory(CID,None))
    assert asyncio.run(p.ncr_factory(CID,None)) == dict(name='F',instanceId=FID)


def snapshot():
    return dict(kind='ncr',action='create',service='NCRCreate',environment=p.environment(),
                name='requested',container_status={},body=dict(container=dict(name='C',instanceId=CID),
                comments='MCP-QUAL:'+'a'*32,nonconformanceName='requested',
                ncrFailureCodes=[dict(instanceId=FID,name='F')]))


def test_native_number_and_wrong_transaction(monkeypatch):
    history=dict(HistoryMainlineId=FID,HistoryId=RID,TxnId=TXN,ContainerId=CID,
                 TxnServiceName='NCRCreate',ReversalStatus='1')
    monkeypatch.setattr(q,'sql_rows',AsyncMock(return_value=[history]))
    monkeypatch.setattr(q,'find_record',AsyncMock(return_value=dict(ContainerId=CID,
                        ChangeCount='1',NonconformanceReportName='000001')))
    monkeypatch.setattr(q,'ncr_failure_assignments',AsyncMock(return_value=[
        dict(NCRFailureCodesId=FID,NCRFailureCodeName='F')]))
    assert asyncio.run(p.ncr_creation_evidence(snapshot(),TXN))['current_record']['NonconformanceReportName']=='000001'
    q.find_record.assert_awaited_once_with('ncr',instance_id=RID)
    with pytest.raises(ValueError):
        asyncio.run(p.ncr_creation_evidence(snapshot(),FID))


def test_factory_rejection_requires_absent_history(monkeypatch):
    snap=snapshot()
    detail=dict(ErrorCode='13500597',Message='Field "Factory" requires input.',Target=None)
    outcome=dict(http_status=400,response_truncated=False,submission_attempted=True,
                 raw_response=json.dumps(dict(ErrorCode='13500597',Details=[detail])))
    monkeypatch.setattr(q,'container_identity',AsyncMock(return_value=(snap['body']['container'],{})))
    monkeypatch.setattr(q,'find_record',AsyncMock(return_value=None))
    monkeypatch.setattr(q,'sql_rows',AsyncMock(side_effect=[[],[dict(HistoryMainlineId=RID)]]))
    assert asyncio.run(ncr_factory_proof(snap,outcome))['native_error_code']=='13500597'
    with pytest.raises(ValueError):
        asyncio.run(ncr_factory_proof(snap,outcome))
    with pytest.raises(ValueError):
        asyncio.run(ncr_factory_proof(snap,dict(outcome,response_truncated=True)))
