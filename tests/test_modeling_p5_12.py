import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_12 as review
from tools import catalog_modeling as catalog, catalog_definitions as defs, catalog_reads

ID, LABEL = '1'*16, '2'*16
FIXTURE = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))


def sample(group):
    return review.examples({'name': 'Category'})[group]


def record(group, key, name):
    result = dict.fromkeys(catalog_reads.fields(group, True))
    result.update(InstanceID=key, Name=name)
    return result


@pytest.fixture
def io(monkeypatch):
    async def contract(g, method, path):
        assert g in defs.ENTITIES and method == 'POST' and path == '/api/' + g
        schema = FIXTURE['contracts'][g]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, FIXTURE['schemas']
    get, submit = AsyncMock(), AsyncMock(return_value='{"internal":"hidden"}')
    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    monkeypatch.setattr(catalog.ReadContext, 'get', get)
    monkeypatch.setattr(catalog, 'request', submit)
    return get, submit


def create(g, fields):
    return json.loads(asyncio.run(catalog.create_catalog_item(g, fields)))


def responses(group, body):
    label = record('MessageCategoryLabels', LABEL, 'Category')
    rows = [{'value': [label]}, label] if group == defs.PORTAL else []
    after = {'InstanceID': ID, **{k[0].upper()+k[1:]: v for k,v in body.items()}}
    if group == defs.PORTAL:
        after['CategoryNotificationMap'] = [dict(Sequence=1, NotificationTypes=[1], DisplayInMessageCenter=True,
                                                DisplayInConcierge=False, MessageCategoryLabel=dict(Name='Category', InstanceId=LABEL))]
    return rows + [{'value': []}, {'value': [after]}, after]


def test_authenticated_create(io):
    get, submit = io
    with review.prev.session() as (schemas, invoke):
        assert defs.ENTITIES <= review.audit.choices(schemas['create_catalog_item']['entity'])
        for g in sorted(defs.ENTITIES):
            body = sample(g)
            submit.reset_mock()
            get.side_effect = responses(g, body)
            out = json.loads(invoke('create_catalog_item', dict(entity=g, fields=body)))
            assert out['submission_state'] == 'acknowledged' and all(out['field_checks'].values()), out
            assert out['readback'] == {'InstanceID': ID, 'Name': body['name']}
            assert 'hidden' not in str(out)
            submit.assert_awaited_once()
            assert submit.await_args.args == ('POST', '/api/'+g)
            if g == defs.PORTAL:
                body[defs.MAP][0]['messageCategoryLabel']['instanceId'] = LABEL
                assert get.await_args.kwargs['params']['$expand'] == 'CategoryNotificationMap'
            assert submit.await_args.kwargs['body'] == body


@pytest.mark.parametrize('group,bad', [
    ('UserConstants', {'variableExpression': '  '}), ('UserConstants', {'dataType': 5}),
    ('UserConstants', {'dataType': True}), ('UserConstants', {'variableUsage': 0}),
    ('Computations', {'computationExpression': 'x\x00y'}), ('Computations', {'resultName': ''}),
    ('Computations', {'resultDataType': 5}), ('Computations', {'decimalScale': -1}),
    ('Computations', {'resultDataType': 4}), ('Computations', {'roundingRule': 9}),
    ('Computations', {'lowerLimit': '11'}), ('Computations', {'upperLimit': 'NaN'}),
    (defs.PORTAL, {'yellowMaxRange': -1}), (defs.PORTAL, {'yellowMinRange': 10}),
    (defs.PORTAL, {defs.MAP: []}), (defs.PORTAL, {defs.MAP: [None]})])
def test_invalid_definition(io, group, bad):
    assert 'error' in create(group, {**sample(group), **bad})
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


@pytest.mark.parametrize('bad', [
    {'notificationTypes': []}, {'notificationTypes': [1, 1]}, {'notificationTypes': [999]},
    {'sequence': -1}, {'messageCategoryLabel': {}}, {'messageCategoryLabel': {'name': 'X', 'cdoTypeName': 'X'}},
    {'displayInConcierge': 1}, {'notificationTypes-Expanded': []}])
def test_bad_mapping(io, bad):
    body = sample(defs.PORTAL)
    body[defs.MAP][0].update(bad)
    assert 'error' in create(defs.PORTAL, body)
    io[1].assert_not_awaited()


@pytest.mark.parametrize('name,seq,code', [('category', 2, 6), ('other', 1, 6), ('other', 2, 1)])
def test_ambiguous_mapping(io, name, seq, code):
    body = sample(defs.PORTAL)
    body[defs.MAP].append(dict(messageCategoryLabel={'name': name}, sequence=seq, notificationTypes=[code]))
    assert 'error' in create(defs.PORTAL, body)
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


def test_wrong_label_stops_preflight_and_create(io):
    get, submit = io
    body = sample(defs.PORTAL)
    body[defs.MAP][0]['messageCategoryLabel']['instanceId'] = LABEL
    get.return_value = record('MessageCategoryLabels', ID, 'Category')
    assert 'error' in json.loads(asyncio.run(catalog.get_catalog_contract(defs.PORTAL, 'create', preflight=body)))
    assert 'error' in create(defs.PORTAL, body)
    submit.assert_not_awaited()


def test_new_required_mapping_field_blocks_before_lookup(io, monkeypatch):
    row = FIXTURE['schemas']['CategoryNotificationMapChanges']
    monkeypatch.setitem(row, 'required', row['required'] + ['extra'])
    contract = json.loads(asyncio.run(catalog.get_catalog_contract(defs.PORTAL, 'create')))
    assert not contract['write_enabled']
    assert 'error' in create(defs.PORTAL, sample(defs.PORTAL))
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


@pytest.mark.parametrize('g', sorted(defs.ENTITIES))
@pytest.mark.parametrize('mode', ['timeout', 'mismatch', 'partial'])
def test_unknown_never_resubmits(io, g, mode):
    get, submit = io
    body = sample(g)
    replies = responses(g, body)
    if mode == 'timeout':
        submit.side_effect = TimeoutError
    elif mode == 'partial':
        replies[-1]['@odata.nextLink'] = 'hidden'
    else:
        key = {'Computations': 'ComputationExpression', 'UserConstants': 'VariableExpression',
               defs.PORTAL: 'CategoryNotificationMap'}[g]
        replies[-1][key] = 'hidden'
    get.side_effect = replies
    out = create(g, body)
    assert out['submission_state'] == 'unknown' and out['readback_required']
    assert 'hidden' not in str(out)
    submit.assert_awaited_once()


def test_enum_rejects_drift_or_partial():
    raw = {'ObjectChanges': {'DataType': {'SelectionValuesEx': [{'Name': 'Integer', 'Value': '1', 'Private': 2}],
                                         'RowCount': 1, 'RecordCount': 1}}}
    def read():
        return defs.enum_result('UserConstants', 'DataType', json.dumps(raw))
    assert read()['values'] == [{'Name': 'Integer', 'Value': 1}]
    raw['ObjectChanges']['DataType']['RecordCount'] = 2
    with pytest.raises(ValueError):
        read()
    raw['ObjectChanges']['DataType']['RecordCount'] = 1
    raw['ObjectChanges']['DataType']['SelectionValuesEx'][0]['Name'] = 'unknown'
    with pytest.raises(ValueError):
        read()
