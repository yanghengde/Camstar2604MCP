"""Exercise P5-26 via the actual dispatchers, with no MES writes."""
import json

import pytest

from scripts import validate_modeling_p5_26 as review
from tests.test_modeling_p5_23 import ARGS, FIELDS, ID, contract, io, member, run
from tools import catalog_modeling as c, catalog_maintenance_scope as scope


def draft(svc, method, path):
    op, schema, schemas = contract(svc, method, path)
    op['parameters'] = []
    return op, schema, schemas


@pytest.mark.parametrize('g', sorted(scope.BASE_DRAFT))
@pytest.mark.parametrize('advanced', [False, True])
def test_new_only(io, g, advanced):
    read, send, swagger, query = io
    swagger.side_effect = draft
    send.side_effect = [json.dumps(dict(InstanceID=ID, ObjectChanges=dict(Description='private', Password='secret')))]
    operation = 'advanced_event' if advanced else 'perform_event'
    info = run(c.get_catalog_contract(g, operation, maintenance=True, keyed=False, preflight={'event_name':'New'}))
    assert info['allowed_events'] == ['New'] and info['preflight']['status'] == 'checks_passed'
    assert not info['concrete_entity_required']
    send.assert_not_awaited()
    out = run(c.perform_catalog_maintenance_event(g, 'New', advanced=advanced))
    assert out['submission_state'] == 'acknowledged' and not out['effect_verified']
    assert out['populated_change_fields'] == ['description'] and 'private' not in str(out)
    slot = 'firstEvent' if advanced else 'event'
    suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
    send.assert_awaited_once()
    assert send.await_args.args == ('POST', f'/api/{g}/{suffix}')
    assert send.await_args.kwargs['body'] == {slot:{'eventName':'New'}}
    read.assert_not_awaited()
    query.assert_not_awaited()


@pytest.mark.parametrize('reply', ['{}', '{"Success":true}', '{"ObjectChanges":{"Name":"existing"}}',
    '{"ObjectChanges":{},"ObjectToChange":{"InstanceID":"1234567890ABCDEF"}}',
    '{"ObjectChanges":{},"objectChanges":{}}', TimeoutError('private')])
def test_draft_ambiguous(io, reply):
    io[2].side_effect = draft
    io[1].side_effect = [reply]
    out = run(c.perform_catalog_maintenance_event('BillMaint', 'New'))
    assert out['submission_state'] == 'unknown' and out['readback_required'] and 'private' not in str(out)
    io[1].assert_awaited_once()


def test_new_rejections(io):
    io[2].side_effect = draft
    for patch in [dict(event_name='Load'), dict(event_name='Save'), dict(second_event_name='Execute'),
                  dict(fields={}), dict(context={}), dict(parameters=[]), dict(expected_name='N'),
                  dict(concrete_entity='BOMs'), dict(before_event_data={}), dict(instance_id=ID)]:
        args = dict(entity='BillMaint', event_name='New') | patch
        assert run(c.perform_catalog_maintenance_event(**args))['submission_state'] == 'not_submitted'
    io[1].assert_not_awaited()


@pytest.mark.parametrize('missing', [True, False])
def test_shop_floor_package(io, missing):
    _, send, _, query = io
    query.side_effect = [member(0), member(0), member(1)]
    if missing:
        send.side_effect = ['{"Success":true}']
    out = run(c.update_catalog_maintenance('ShopFloorSettingses', fields=FIELDS, **ARGS))
    assert out['effect_verified'] is not missing
    assert out['submission_state'] == ('unknown' if missing else 'acknowledged')
    assert send.await_args.args == ('PUT', '/api/ShopFloorSettingsMaint/' + ID)
    send.assert_awaited_once()


def test_mcp_draft_and_inventory(io):
    io[2].side_effect = draft
    io[1].side_effect = ['{"ObjectChanges":{}}']
    with review.prior.prev.session() as (_, invoke):
        from agent.llm_client import openai_tools
        rows, report = review.reconcile(review.prior.audit.Mapper(openai_tools))
        assert len(rows) == 120 and report['native_remaining'] == 85
        assert report['added'] == {'event':16, 'advanced':16, 'native_update':3}
        assert report['covered'] == 3639 and report['remaining'] == 197
        result = json.loads(invoke(review.bases.EVENT, dict(entity='Maintenance', event_name='New', advanced=True)))
        assert result['submission_state'] == 'acknowledged'
        io[1].assert_awaited_once()
