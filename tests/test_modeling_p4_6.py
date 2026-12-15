import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p4_6 as audit
from tools import catalog_modeling as catalog, modeling_maintenance as native

ID = '0021be8000000003'
ROW = dict(Name='P46', Revision='B', InstanceID=ID, IsRevOfRcd=False)
REF = dict(name='P46', revision='B', instanceId=ID, useROR=False)


def test_scope():
    rows = audit.audit.load_rows('modeling-p4-6-binding.csv')
    assert len(rows) == len({r['维护服务'] for r in rows}) == 299
    legacy = {r['维护服务'] for r in rows if r['事件入口'] == '已有事件工具'}
    electronics = {r['group'] for r in audit.audit.load_rows('es-01-routes.csv')
                   if r['operation'] == 'perform_event'}
    assert len(legacy) == 14 and len(electronics) == 13
    second = {r['group'] for r in audit.audit.load_rows('es-02-routes.csv')
              if r['tool'] == 'perform_catalog_maintenance_event'}
    assert len(second) == 9
    assert legacy | electronics | second == set(audit.SERVICES)
    for row in rows:
        supported = row['目标类型'] in ('RevisionedObjectRef', 'NamedObjectRef')
        assert int(row['通过的键与事件组合数']) == (4 if supported else 0)


@pytest.fixture
def http(monkeypatch):
    def model(**fields):
        return dict(type='object', properties=fields)
    text = dict(type='string')
    target = model(name=text, revision=text, instanceId=text, useROR=dict(type='boolean'))
    context = model(objectToChange=target, comments=text)
    event = model(eventName=text)
    schema = model(event=event, data=context, firstEvent=event, secondEvent=event,
                   beforeEventData=context, afterEventData=context)
    monkeypatch.setattr(native, '_contract', AsyncMock(return_value=({}, schema, {})))
    monkeypatch.setattr(native.ReadContext, 'resolve', AsyncMock(return_value=ROW))
    send = AsyncMock(return_value=json.dumps({'InstanceID': '', 'ObjectToChange': None}))
    monkeypatch.setattr(native, 'request', send)
    return send


def invoke(**kwargs):
    args = dict(instance_id=ID, expected_name='P46', expected_revision='B')
    return json.loads(asyncio.run(catalog.perform_catalog_maintenance_event(
        'Products', 'Load', **{**args, **kwargs})))


@pytest.mark.parametrize('advanced', [True, False])
def test_auto_quoted_key_and_target(http, advanced):
    opts = {'before_event_data': {'comments': 'note'}} if advanced else {'fields': {'comments': 'note'}}
    result = invoke(advanced=advanced, **opts)
    http.assert_awaited_once()
    suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
    assert http.await_args.args == ('POST', f"/api/ProductMaint('{ID}')/{suffix}")
    body = http.await_args.kwargs['body']
    assert body['beforeEventData' if advanced else 'data'] == dict(objectToChange=REF, comments='note')
    assert result['target_echo'] == 'missing' and not result['effect_verified'] and result['readback_required']


@pytest.mark.parametrize('bad', [None, {'instanceId': '0' * 16}, {'revision': 'A'}, {'name': 'other'},
                                 {'useROR': True}, {'revision': None}])
def test_reject_conflicts_before_post(http, bad):
    for opts in [dict(fields={'ObjectToChange': bad}), dict(advanced=True, after_event_data={'objectToChange': bad})]:
        assert invoke(**opts)['submission_state'] == 'not_submitted'
    http.assert_not_awaited()


@pytest.mark.parametrize('response,echo,state', [
    ('❌ HTTP 400 Error', 'missing', 'unknown'),
    (json.dumps({'InstanceID': ID}), 'missing', 'acknowledged'),
    (json.dumps({'ObjectToChange': REF}), 'matched', 'acknowledged'),
    (json.dumps({'objectToChange': dict(REF, revision='A')}), 'conflict', 'unknown'),
    (json.dumps({'objectToChange': dict(REF, useROR=True)}), 'conflict', 'unknown'),
])
def test_echo_does_not_verify_effect_or_trigger_retry(http, response, echo, state):
    http.return_value = response
    result = invoke(key_format='path')
    assert result['target_echo'] == echo and result['submission_state'] == state
    assert not result['effect_verified'] and result['readback_required']
    http.assert_awaited_once()


def test_freeze_requires_identity(http):
    for name in ('Freeze', 'UnFreeze'):
        raw = asyncio.run(catalog.perform_catalog_maintenance_event('Products', name))
        assert json.loads(raw)['submission_state'] == 'not_submitted'
    http.assert_not_awaited()
