"""Mock-only tests for base dispatch. No MES writes or persistent plans."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import validate_modeling_p5_17 as review
from tools import bom_modeling, collection_modeling, catalog_dispatch as d, catalog_modeling as c

ID = 'a'*16


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def io(monkeypatch):
    source = json.loads((Path(__file__).parent/'fixtures/catalog_change_fields.json').read_text('utf8'))
    async def contract(g, method, path):
        schema = source['contracts'][g]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, {}
    swagger = AsyncMock(side_effect=contract)
    read = AsyncMock()
    send = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(c.native, 'read_operation_contract', swagger)
    monkeypatch.setattr(c.ReadContext, 'get', read)
    monkeypatch.setattr(c, 'request', send)
    return swagger, read, send


@pytest.mark.parametrize('base', sorted(d.BASES))
def test_explicit_selection_required(base, io):
    for child in (None, '', '../BOMs', base, 'ExternalPermissions', 'V4_SystemSecurityGroups'):
        opts = dict(concrete_entity=child)
        for coro in (c.create_catalog_item(base, {'name':'A'}, **opts),
                     c.update_catalog_item(base, ID, 'A', {'notes':'n'}, **opts)):
            assert run(coro)['submission_state'] == 'not_submitted'
    for call in io:
        call.assert_not_awaited()


def test_routes_distinct_from_direct_writes(io):
    matrix = review.routes()
    assert len(matrix) == 13
    for base, ops in matrix.items():
        for action, children in ops.items():
            assert children and set(children) <= d.CHILDREN[base]
            for child in children:
                assert d.resolve(base, child, action, c._write_entities(action)) == child
                if child not in d.PLANS:
                    assert c._route(child, action)[1].split('/')[2] == child
    assert 'SummaryTableDefs' not in matrix['NamedDataObjectEntitySubEntities']['create']
    assert 'SummaryTableDefs' in matrix['NamedDataObjectEntitySubEntities']['update']
    assert 'isImages' not in matrix['RevisionedObjectEntitySubEntities']['create']
    assert 'isImages' in matrix['RevisionedObjectEntitySubEntities']['update']
    for coro in (c.get_catalog_contract('Bills','create', concrete_entity='TaskLists'),
                 c.get_catalog_contract('Bills','delete', concrete_entity='BOMs'),
                 c.get_catalog_contract('Bills','create', maintenance=True, concrete_entity='BOMs'),
                 c.create_catalog_item('Bills', {}, concrete_entity='PriorityCodes'),
                 c.update_catalog_item('PriorityCodes', ID, 'A', {}, concrete_entity='PriorityCodes')):
        assert 'error' in run(coro)
    for call in io:
        call.assert_not_awaited()


def test_authenticated_contract_and_single_child_write(io):
    swagger, read, send = io
    target = dict(Name='A', InstanceID=ID, IsFrozen=False, InstanceLocked=False,
                  Description='D', Notes=None, RelativePriority=3)
    opts = dict(entity='UserCodeWithWMs', concrete_entity='PriorityCodes')
    with review.prev.session() as (_, invoke):
        info = json.loads(invoke('get_catalog_contract', dict(**opts,operation='create')))
        assert info['path'] == '/api/PriorityCodes' and info['write_enabled']
        assert info['concrete_entity'] == 'PriorityCodes' and info['base_entity'] == opts['entity']
        read.side_effect = [{'value':[]}, {'value':[target]},target]
        body = dict(name='A',description='D',relativePriority=3)
        result = json.loads(invoke('create_catalog_item', dict(**opts,fields=body)))
        assert result['submission_state'] == 'acknowledged'
        send.assert_awaited_once_with('POST','/api/PriorityCodes', body=body, response_formatter=c.raw_json)
        send.reset_mock()
        read.side_effect = [target, dict(target, RelativePriority=4)]
        result = json.loads(invoke('update_catalog_item', dict(**opts,instance_id=ID,expected_name='A',
                                                              fields={'relativePriority':4})))
        assert result['field_checks']['RelativePriority']
        send.assert_awaited_once_with('PUT','/api/PriorityCodes/'+ID,body={'relativePriority':4},response_formatter=c.raw_json)
        assert all(call.args[0]=='PriorityCodes' for call in swagger.await_args_list)
        send.reset_mock()
        plan_args = dict(entity='DataCollectionDefs', concrete_entity='UserDataCollectionDefs',
                         fields=dict(name='D', revision='1', changes={'description':'Draft'}))
        from unittest.mock import patch
        with patch.object(collection_modeling, 'build_definition', AsyncMock(return_value={'target_id':None})), \
             patch.object(collection_modeling, 'save_plan', return_value=dict(plan_id='p', plan_digest='d', submitted=False)):
            plan = json.loads(invoke('create_catalog_item', plan_args))
        assert plan['submission_state']=='not_submitted' and plan['confirmation_required']
        assert plan['execute_tool']=='execute_data_collection_change'
        send.assert_not_awaited()


def test_no_fallback_on_unknown(io):
    swagger, read, send = io
    read.return_value = {'value':[]}
    send.side_effect = TimeoutError()
    out = run(c.create_catalog_item('UserCodes', {'name':'Example'}, concrete_entity='CommentTypes'))
    assert out['submission_state'] == 'unknown'
    assert send.await_count == swagger.await_count == 1


def test_preserves_connection_guard(io):
    _, read, send = io
    opts = dict(entity='DataTransports', concrete_entity='SMTPTransports')
    args = dict(fields={'name':'Mail','password':'private'},connection_profile=None)
    info = run(c.get_catalog_contract(**opts, operation='create', preflight=args))
    assert info['preflight']['status'] == 'blocked'
    out = run(c.create_catalog_item(**opts, **args))
    assert out['submission_state'] == 'not_submitted' and 'private' not in str((info, out))
    read.assert_not_awaited()
    send.assert_not_awaited()


@pytest.mark.parametrize('base,child', [('Bills','BOMs'), ('RevisionedObjectEntitySubEntities','BOMs'),
                                       ('DataCollectionDefs','DataPointCollectionDefs'),
                                       ('DataCollectionDefs','UserDataCollectionDefs')])
def test_specialized_plan_guard(monkeypatch, io, base, child):
    bom = child == 'BOMs'
    module = bom_modeling if bom else collection_modeling
    build = AsyncMock(return_value={'target_id':None})
    save = Mock(return_value=dict(plan_id='test',plan_digest='digest',submitted=False))
    monkeypatch.setattr(module, 'build_bom' if bom else 'build_definition', build)
    monkeypatch.setattr(module, 'save_plan', save)
    opts = dict(entity=base, concrete_entity=child)
    info = run(c.get_catalog_contract(**opts,operation='create'))
    assert info['mode']=='prepare_only' and info['confirmation_required']
    build.assert_not_awaited()
    fields = {'changes':{'description':'D'}}
    out = run(c.create_catalog_item(**opts, fields=dict(name='A',revision='1',**fields)))
    assert out['execute_tool']==info['execute_tool'] and out['submission_state']=='not_submitted'
    assert out['confirmation_required'] and not out['submitted']
    if not bom:
        assert build.await_args.args[0]==d.COLLECTIONS[child]
    save.reset_mock()
    update = dict(**opts, fields=fields, instance_id=ID,expected_name='A',expected_revision='1')
    build.return_value = {'target_id':'b'*16}
    assert 'error' in run(c.update_catalog_item(**update))
    assert 'error' in run(c.update_catalog_item(**{**update,'expected_revision':None}))
    save.assert_not_called()
    build.return_value = {'target_id':ID}
    assert run(c.update_catalog_item(**update))['plan_id']=='test'
    save.assert_called_once()
    for call in io:
        call.assert_not_awaited()
