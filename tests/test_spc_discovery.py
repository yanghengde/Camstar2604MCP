import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent import spc_chat as chat
from core import chat_charts as charts
from tools import spc_discovery as discovery


def turns(*questions):
    return [dict(role='user',content=q) for q in questions]


@pytest.fixture
def store(tmp_path,monkeypatch):
    store=charts.ChartStore(tmp_path/'charts.sqlite')
    monkeypatch.setattr(charts,'STORE',store)
    monkeypatch.setattr(charts,'ENABLE_CHAT_CHARTS',True)
    return store


@pytest.mark.parametrize('question,expected',[
    ('给我来一些spc的示例图','demo'),('给我展示一些 SPC 图','demo'),
    ('查看之前的SPC测试图','history'),('SPC全局数据查询','list'),
    ('从系统自动找SPC数据出图','trend'),('不要生成SPC示例图',None),
    ('如何配置SPC控制图',None),('从系统找一个容器',None),
])
def test_intent(question,expected):
    assert chat.intent(turns(question))==expected


def test_full_demo_and_scoped_history(store):
    events,extra,_=asyncio.run(chat.render(turns('显示全部六种SPC示例图'),'user','original'))
    saved=store.list('user','original',extra)
    assert len(saved)==len([e for e in events if e['type']=='chart'])==6
    for item in saved:
        chart=store.get('user','original',item['id'])
        assert '模拟' in chart['subtitle'] and len(chart['panels'][0]['rows'])==20
        assert any(r['signal'] for r in chart['panels'][0]['rows'])
    assert not store.recent_spc('someone-else')
    _,replay,_=asyncio.run(chat.render(turns('查看SPC历史图“注胶量”'),'user','second'))
    assert len(store.list('user','second',replay))==1
    assert len(store.recent_spc('user'))==6
    assert chat.intent(turns('给我来一些spc的示例图','你直接展示图，你本地应该有的吧','你从系统中找一个呗'))=='trend'


def test_bad_candidate_does_not_end_discovery(monkeypatch):
    row={key.split('.')[1]:'x' for key in discovery.FIELDS}
    sources=dict(rows=[dict(row,ContainerName='bad'),dict(row,ContainerName='good')],next_offset=None)
    monkeypatch.setattr(discovery,'list_spc_data_sources',AsyncMock(return_value=json.dumps(sources)))
    monkeypatch.setattr(discovery.q,'sql_rows',AsyncMock(side_effect=[[],[
        dict(DataPointHistoryDetailId='b'),dict(DataPointHistoryDetailId='a')]]))
    trend=AsyncMock(return_value='{"complete":true}')
    monkeypatch.setattr(discovery.history,'get_spc_parameter_trend',trend)
    response=json.loads(asyncio.run(discovery.find_spc_trend()))
    trend.assert_awaited_once_with(['a','b'])
    assert response['discovery']['ContainerName']=='good'
    assert response['skipped'][0]['container']=='bad'


def test_failed_read_is_not_empty(monkeypatch):
    read=AsyncMock(side_effect=ValueError('offline'))
    monkeypatch.setattr(discovery.q,'sql_rows',read)
    data=json.loads(asyncio.run(discovery.list_spc_data_sources("A'B")))
    assert "N'A''B'" in read.await_args.args[0]
    assert 'rows' not in data and data['error']=='offline'
    assert 'error' in json.loads(asyncio.run(discovery.list_spc_data_sources(limit=1000)))
    assert read.await_count==1
