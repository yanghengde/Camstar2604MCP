import asyncio
import json
import os

import pytest

from tests.test_modeling_p5_31 import mock, run, ID, NAME, ABSENT
from tools import catalog_modeling as c, catalog_guarded_delete as d, catalog_typed_delete as typed
from tools.catalog_image_revision import FILE
from scripts import validate_modeling_p5_34 as review

CASES = [(base, child) for base, children in typed.BASES.items() for child in children]
CASES.extend((None, child) for child in sorted(typed.DIRECT))


@pytest.fixture
def target(mock, monkeypatch):
    def setup(base, child):
        rev, data, row, send = mock(child)
        cfg = json.loads(os.environ['CAMSTAR_DELETE_TARGET'])
        if child in typed.VERSIONED:
            rev = cfg['revision'] = data['Revision'] = row['TargetRevision'] = 'A'
        if base:
            cfg.update(entity=base, concrete_entity=child)
        monkeypatch.setenv('CAMSTAR_DELETE_TARGET', json.dumps(cfg))
        if child == 'BonusReasonGroups':
            data.update(Entries=[], Groups=[], ResolvedEntries=[], DefaultForObjectTypes=[])
        if child == 'isImages':
            data.update(dict.fromkeys(FILE))
            data.update(IsAttachment=False, UploadFile=False)

        async def request(method, path, **kw):
            if method == 'DELETE':
                kw['request_evidence'].update(http_status=200)
                return '{"Success":true}'
            return ABSENT

        send.side_effect = request
        return rev, data, row, send
    return setup


@pytest.mark.parametrize('base,child', CASES)
def test_exact_route(target, base, child):
    rev, _, _, send = target(base, child)
    g = base or child
    opts = dict(typed_base=True, concrete_entity=child) if base else {}
    info = run(c.get_catalog_contract(g, 'delete', **opts))
    assert info['write_enabled'] and info['deletion_profile_required']
    assert info['expected_revision_required'] == bool(rev)
    if base:
        discovery = run(c.get_catalog_contract(g, 'delete', typed_base=True))
        assert not discovery['write_enabled'] and child in discovery['concrete_entities']
    impact = run(c.get_catalog_item(g, name=NAME, revision=rev, instance_id=ID,
                                   concrete_entity=child if base else None, view='deletion_impact'))
    assert impact['decision'] == 'no_findings_in_scope'
    send.assert_not_awaited()
    result = run(c.delete_catalog_item(g, ID, NAME, rev, **opts))
    assert result['submission_state'] == 'acknowledged'
    assert result['current_revision_verified'] == bool(rev)
    path = f'/api/{g}/{ID}'
    expected = [('DELETE', path), ('GET', path)]
    if base:
        expected.append(('GET', f'/api/{child}/{ID}'))
    assert [call.args for call in send.await_args_list] == expected


@pytest.mark.parametrize('base,child', CASES)
def test_reference_blocks(target, base, child):
    rev, _, row, send = target(base, child)
    row['N0'] = '1'
    result = run(c.delete_catalog_item(base or child, ID, NAME, rev, bool(base), child if base else None))
    assert result['decision'] == 'blocked' and d.references(child)[0] in result['blockers']
    send.assert_not_awaited()


@pytest.mark.parametrize('failure', ['profile','mismatch','stale','missing','wrong','implicit','ror','readback'])
def test_base_boundaries(target, monkeypatch, failure):
    base, child = 'MaintenanceReqs', 'DateReqs'
    rev, data, row, send = target(base, child)
    if failure == 'profile':
        cfg = json.loads(os.environ['CAMSTAR_DELETE_TARGET'])
        cfg['entity'] = cfg.pop('concrete_entity')
        monkeypatch.setenv('CAMSTAR_DELETE_TARGET', json.dumps(cfg))
    elif failure == 'mismatch':
        d.net.read.side_effect = [dict(data, Name='other')]
    elif failure == 'stale':
        d.query_rows.side_effect = [[row], [dict(row, ChangeCount='2')]]
    elif failure == 'ror':
        data['IsRevOfRcd'] = True
    elif failure == 'readback':
        request = send.side_effect

        async def respond(method, path, **kw):
            if child in path:
                return '{}'
            return await request(method, path, **kw)

        send.side_effect = respond
    selected = {'missing': None, 'wrong': 'TaskLists'}.get(failure, child)
    raw = asyncio.run(c.delete_catalog_item(base, ID, NAME, rev, failure != 'implicit', selected))
    if failure == 'readback':
        assert json.loads(raw)['submission_state'] == 'unknown'
        assert [x.args[0] for x in send.await_args_list] == ['DELETE', 'GET', 'GET']
    else:
        send.assert_not_awaited()
        if failure == 'profile':
            assert 'deployment_target' in json.loads(raw)['blockers']


@pytest.mark.parametrize('base,child,field,value', [
    ('ObjectGroups','BonusReasonGroups','Entries',[{}]),
    (None,'isImages','FileVersion','1'),
    (None,'isImages','UploadFile',None),
])
def test_attached_content(target, base, child, field, value):
    rev, data, _, send = target(base, child)
    data[field] = value
    result = run(c.delete_catalog_item(base or child, ID, NAME, rev, bool(base), child if base else None))
    assert result['submission_state'] == 'not_submitted'
    send.assert_not_awaited()


def test_coverage():
    from agent.llm_client import register_tools
    mapper = review.prior.audit.Mapper(asyncio.run(register_tools()))
    rows, report = review.reconcile(mapper)
    assert len(rows) == 25 and report['added'] == 14 and report['delete_remaining'] == 11
    assert len(CASES) == 26 and len(review.TARGETS) == 19
