"""Read-only impact view, including incomplete and conflicting evidence."""
import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest

from tools import resource_impact as impact, resources

RID, G1, G2, OTHER = (c * 16 for c in 'abcd')
DEVICE = dict(Name='Mill', InstanceID=RID, ChildResources=[], ParentResource=None,
              IsFrozen=False, InstanceLocked=False)
STATE = dict(ResourceId=RID, ResourceName='Mill', ResourceChangeCount='0', StatusChangeCount='2',
             IsFrozen='false', ChildCount='0', ParentResourceId='', ActiveMfgOrderId='', MfgOrderId='',
             SetupId='', ProductId='', Run='', MaintenanceClassId='', ProductionStatusId=OTHER)
COUNTS = dict(ResourceId=RID, CurrentContainers='0', OpenRepairJobs='0', RepairOrderDetails='0',
              HistoryRows='0', MaintenanceStatuses='0', DirectGroups='0', GroupTotal='0')


def inspect(**kwargs):
    return json.loads(asyncio.run(resources.get_resource_details(view='deletion_impact', **kwargs)))


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(impact.plans, 'PLAN_DB', tmp_path / 'plans.sqlite3')
    monkeypatch.setattr(impact.ops, 'read_resource', AsyncMock(return_value=DEVICE))
    monkeypatch.setattr(impact.ops, 'operational', AsyncMock(return_value=STATE))
    monkeypatch.setattr(impact.ops, 'maintenance_rows', AsyncMock(return_value=[]))
    monkeypatch.setattr(impact, 'query_rows', AsyncMock(return_value=[COUNTS]))
    monkeypatch.setattr(impact.ReadContext, 'get', AsyncMock(return_value={'value': []}))


def test_no_delete_permission_even_when_no_findings(offline):
    out = inspect(name='Mill')
    assert out['decision'] == 'no_findings_in_scope' and out['complete']
    assert not out['deletion_supported'] and not out['unknown'] and not out['blockers']
    assert not impact.plans.PLAN_DB.exists()
    assert impact.ops.read_resource.await_count == impact.ops.operational.await_count == 2
    sql = impact.query_rows.call_args.args[0]
    assert sql.startswith('SELECT ') and RID in sql and 'Mill' not in sql


@pytest.mark.parametrize('name,rid', [('wrong', RID), ('Mill', OTHER), ('Mill', "x' OR 1=1")])
def test_target_mismatch_stops_lookups(offline, name, rid):
    assert inspect(name=name, instance_id=rid)['unknown'] == ['identity']
    impact.query_rows.assert_not_awaited()
    impact.ops.operational.assert_not_awaited()


def test_blockers_and_partial_evidence(offline):
    impact.ops.read_resource.return_value = dict(DEVICE, InstanceLocked=True, ChildResources=[{'InstanceId': OTHER}])
    impact.ops.operational.return_value = dict(STATE, ChildCount='1', ActiveMfgOrderId=G1)
    impact.ops.maintenance_rows.return_value = [{'ParentId': RID, 'MaintenanceReqId': G2}]
    impact.query_rows.return_value = [dict(COUNTS, CurrentContainers='2', OpenRepairJobs='1',
                                          HistoryRows='15', MaintenanceStatuses='1')]
    impact.ReadContext.get.return_value = {'value': [], '@odata.nextLink': 'more'}
    result = inspect(instance_id=RID)
    assert result['decision'] == 'blocked' and not result['complete']
    assert {'protection', 'hierarchy', 'runtime', 'maintenance', 'CurrentContainers', 'OpenRepairJobs',
            'HistoryRows', 'MaintenanceStatuses'} <= set(result['blockers'])
    assert result['unknown'] == ['groups', 'specs']
    assert result['checks']['HistoryRows']['evidence'] == 15


def group(key, entries=(), children=(), resolved=()):
    return {'InstanceID': key, 'Name': key[0], 'Entries': [{'InstanceId': i} for i in entries],
            'Groups': [{'InstanceID': i} for i in children],
            'ResolvedEntries': [{'InstanceId': i} for i in resolved]}


def test_nested_group_and_spec(offline):
    rows = [group(G1, [RID]), group(G2, children=[G1], resolved=[RID])]
    impact.ReadContext.get.side_effect = [{'value': rows}, *rows]
    spec = dict(SpecId=OTHER, SpecName='cut', SpecRevision='A', ResourceGroupId=G2)
    impact.query_rows.side_effect = [[dict(COUNTS, GroupTotal=2, DirectGroups='1')], [spec]]
    result = inspect(name='Mill')
    assert result['complete'] and result['decision'] == 'blocked'
    members = result['checks']['groups']['evidence']
    assert members[0]['direct'] and members[1]['via_subgroup'] and members[1]['resolved']
    assert result['checks']['specs']['evidence'] == [spec]
    assert G2.upper() in impact.query_rows.call_args.args[0]


@pytest.mark.parametrize('links', [[G1], [G2], [RID, RID]])
def test_invalid_or_cyclic_groups(offline, links):
    row = group(G1, children=links)
    impact.ReadContext.get.side_effect = [{'value': [row]}, row]
    impact.query_rows.return_value = [dict(COUNTS, GroupTotal='1')]
    out = inspect(name='Mill')
    assert out['decision'] == 'unknown' and 'groups' in out['unknown']


@pytest.mark.parametrize('counts', [[], [dict(COUNTS, ResourceId=G1)], [dict(COUNTS, CurrentContainers=True)],
                                    [dict(COUNTS, HistoryRows='-1')], [dict(COUNTS, GroupTotal='1')]])
def test_no_false_zero_on_truncation_or_wrong_id(offline, counts):
    impact.query_rows.return_value = counts
    result = inspect(instance_id=RID)
    assert result['decision'] == 'unknown' and not result['complete']


def test_failure_keeps_other_checks_and_suppresses_raw_errors(offline):
    impact.ops.maintenance_rows.side_effect = ValueError('403 private server message')
    impact.ops.operational.side_effect = [STATE, dict(STATE, ResourceChangeCount='1')]
    result = inspect(name='Mill')
    assert result['unknown'] == ['maintenance', 'changed']
    assert 'private' not in json.dumps(result)
    assert result['checks']['CurrentContainers']['status'] == 'not_found'


def test_missing_status_is_not_an_idle_device(offline):
    impact.ops.operational.return_value = dict(STATE, ProductionStatusId='')
    result = inspect(name='Mill')
    assert result['unknown'] == ['runtime'] and result['decision'] == 'unknown'


def test_known_history_still_blocks_when_operational_access_denied(offline):
    impact.ops.operational.side_effect = ValueError('permission denied')
    impact.query_rows.return_value = [dict(COUNTS, HistoryRows='1')]
    result = inspect(name='Mill')
    assert result['decision'] == 'blocked' and result['blockers'] == ['HistoryRows']
    assert {'protection', 'runtime', 'hierarchy', 'changed'} <= set(result['unknown'])


def test_validation_retains_only_aggregates(offline, monkeypatch):
    from scripts.validate_resource_impact import validate
    monkeypatch.setattr(resources, 'list_resources', AsyncMock(return_value=json.dumps(
        {'complete': True, 'resources': [DEVICE]})))
    result = asyncio.run(validate())
    assert result['decisions'] == {'no_findings_in_scope': 1}
    assert RID not in json.dumps(result) and 'Mill' not in json.dumps(result)


def test_pending_plans_are_scoped_and_read_only(offline):
    env = impact.plans.environments()
    with sqlite3.connect(impact.plans.PLAN_DB) as db:
        db.execute('CREATE TABLE plans(id TEXT,state TEXT,payload TEXT)')
        for key, state, context, resources_, deps in [
            ('a', 'unknown', env, ['resource:' + RID], []),
            ('b', 'in_flight', env, ['resource-name:mill'], []),
            ('c', 'in_flight', env, [], [{'entity': 'Resources', 'id': RID}]),
            ('d', 'ready', env, ['resource:' + RID], []),
            ('e', 'unknown', {}, ['resource:' + RID], []),
            ('f', 'unknown', env, ['resource:' + OTHER], []),
        ]:
            snap = dict(environments=context, resources=resources_, dependencies=deps)
            db.execute('INSERT INTO plans VALUES(?,?,?)', (key, state, json.dumps({'snapshot': snap})))
    result = inspect(instance_id=RID)
    assert {r['plan_id'] for r in result['checks']['pending']['evidence']} == {'a', 'b', 'c'}
    assert result['decision'] == 'blocked'
