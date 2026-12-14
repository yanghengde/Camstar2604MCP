"""No live DELETE. Test dependency guards and verify the registered API delta."""
import asyncio
import pytest

from scripts import validate_modeling_p5_27 as review
from tests.test_catalog_deletion import ID, NAME, io, run, sql_row, target
from tools import catalog_deletion as d, catalog_modeling as c
from tools import catalog_delete_dependencies as deps


@pytest.mark.parametrize('entity', sorted(deps.ENTITIES))
def test_entity_specific_reference_blocks(io, entity):
    get, query, send = io
    get.return_value = target(entity)
    row = sql_row(entity)
    row['N'+str(len(d.COMMON + d.LINKS[entity])-1)] = '1'
    query.return_value = [row]
    out = run(c.delete_catalog_item(entity, ID, NAME))
    assert out['submission_state'] == 'not_submitted' and out['blockers'] == [d.LINKS[entity][-1]]
    send.assert_not_awaited()
    sql = d.sql(entity, ID)
    cdo, table, prefix = deps.STORAGE[entity]
    assert f"c.CDOName='{cdo}'" in sql and 'c.CDODefID=d.CDOTypeId' in sql
    assert f'FROM [{table}] d' in sql and f'd.[{prefix}Id]' in sql
    assert 'NOT EXISTS' in sql and 'CDOFields' in sql


@pytest.mark.parametrize('entity', sorted(deps.GROUPS))
def test_empty_group_required(io, entity):
    get, query, send = io
    get.return_value = dict(target(entity), ResolvedEntries=[{'Name':'child'}])
    query.return_value = [sql_row(entity)]
    out = run(c.delete_catalog_item(entity, ID, NAME))
    assert out['decision'] == 'blocked' and 'ResolvedEntries' in out['blockers']
    send.assert_not_awaited()


def test_no_type_match_or_opaque_reference(io):
    get, query, send = io
    get.return_value = target('WebParts')
    query.return_value = []
    out = run(c.delete_catalog_item('WebParts', ID, NAME))
    assert out['unknown'] == 'type_and_references' and not out['complete']
    assert 'DeveloperPersonalizationId IS NULL' in query.await_args.args[0]
    send.assert_not_awaited()


def test_special_columns():
    assert 'r.[ViolationName]=d.[SPCRuleViolationName]' in d.sql('SPCViolations')
    assert 'RecordDecisionTreeHistory.DecisionTreeId' in d.LINKS['UIPageFlows']
    assert 'SwitchingRuleDetails.ToInspectionLevelId' in d.LINKS['InspectionLevels']
    assert 'SamplingPlanDetails.AQLLevelId' in d.LINKS['AQLLevels']
    assert 'ModelingESigHistoryDetail.CosignReasonId' in d.LINKS['ESigCosignReasons']


def test_impact_only_for_sampling_levels(io):
    for entity in deps.LEVELS:
        assert 'error' in run(c.get_catalog_item(entity, instance_id=ID))
        assert 'error' in run(c.get_catalog_contract(entity, 'update'))
    for mock in io:
        mock.assert_not_awaited()


@pytest.mark.parametrize('entity', sorted(d.OTHER_LIMITS.keys()-d.guarded.ENTITIES))
def test_contract_only(io, entity):
    info = run(c.get_catalog_contract(entity, 'delete'))
    assert info['write_enabled'] is False and info['support_note'] == d.OTHER_LIMITS[entity]
    assert info['checked_references'] == []
    assert 'error' in run(c.delete_catalog_item(entity, ID, NAME))
    io[2].assert_not_awaited()


@pytest.mark.parametrize('reply', [TimeoutError(), '{"success":false}', 'invalid'])
def test_no_replay_after_uncertain_delete(io, reply):
    get, query, send = io
    get.return_value = target('InspectionLevels')
    query.return_value = [sql_row('InspectionLevels')]
    send.side_effect = [reply]
    result = run(c.delete_catalog_item('InspectionLevels', ID, NAME))
    assert result['submission_state'] == 'unknown' and result['readback_required']
    send.assert_awaited_once()


def test_delete_delta():
    from agent.llm_client import register_tools
    routes, report = review.reconcile(review.prior.audit.Mapper(asyncio.run(register_tools())))
    assert len(routes) == 63 and report['delete_remaining'] == 40
    assert (report['added'], report['covered'], report['remaining']) == (23, 3662, 174)
    assert {g for g, row in routes.items() if row[2] == review.TOOL} == deps.ENTITIES
    assert not (deps.ENTITIES & d.LIMITS.keys())
