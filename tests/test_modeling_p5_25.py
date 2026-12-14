import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as c, catalog_deletion as deletion

choices = c.maintenance_choices
REF = {'$ref': choices.PREFIX + 'NamedObjectRef'}


def run(coro):
    return json.loads(asyncio.run(coro))


def swagger(g):
    props = {'changePackageToAssign': REF, 'whereUsedConfig': REF}
    schemas = {g: {'type': 'object', 'properties': props},
               'NamedObjectRef': {'properties': {k: {'type': 'string'} for k in ('name', 'instanceId')}}}
    if g in choices.CHANGES:
        target = choices.CHANGES[g]
        props['objectChanges'] = {'$ref': choices.PREFIX + target}
        schemas[target] = {'properties': dict.fromkeys(('billType', 'defaultProductType',
                                                        'workstation', 'workstationGroup'), REF)}
    body = {'schema': {'$ref': choices.PREFIX + g}}
    return {'responses': {'200': {}}, 'requestBody': {'content': {'application/json': body}},
            'parameters': [{'name': 'selectionValuesExpression', 'in': 'query', 'schema': {'type': 'string'}}]}, schemas


@pytest.mark.parametrize('g,field', [(g, e) for g, fields in choices.FIELDS.items() for e in fields])
def test_reference_query(monkeypatch, g, field):
    monkeypatch.setattr(c.native, 'read_operation_contract', AsyncMock(return_value=swagger(g)))
    key = field.split('.')[-1]
    data = {key: {'SelectionValuesEx': [{'Name': 'N', 'InstanceID': '1234567890ABCDEF', 'Extra': 'secret'}],
                  'RecordCount': 2}}
    if '.' in field:
        data = {'ObjectChanges': data}
    post = AsyncMock(return_value=json.dumps(data))
    monkeypatch.setattr(c.native, 'request', post)
    info = run(c.get_catalog_contract(g, 'selection_values', maintenance=True))
    assert info['selection_enabled'] and field in info['allowed_expressions'] and not info['write_enabled']
    post.assert_not_awaited()
    result = run(c.request_catalog_selection_values(g, field, {}, True))
    assert result['complete'] is False
    for part in field.split('.'):
        result = result[part]
    assert result['SelectionValuesEx'] == [{'Name': 'N', 'InstanceId': '1234567890ABCDEF'}]
    post.assert_awaited_once_with('POST', f'/api/{g}/RequestSelectionValues', body={},
                                  params={'selectionValuesExpression': field}, response_formatter=choices.raw_json)


@pytest.mark.parametrize('patch', [dict(maintenance=False), dict(fields={'ObjectToChange': {}}),
                                   dict(choice_offset=1), dict(concrete_entity='BOMs'),
                                   dict(selection_values_expression='ObjectChanges.Workstation')])
def test_no_arbitrary_form(monkeypatch, patch):
    lookup = AsyncMock()
    monkeypatch.setattr(c.native, 'read_operation_contract', lookup)
    args = dict(maintenance=True, selection_values_expression='WhereUsedConfig')
    assert 'error' in run(c.request_catalog_selection_values('BillMaint', **(args | patch)))
    lookup.assert_not_awaited()


def test_drift_and_error_redaction(monkeypatch):
    g = 'BillMaint'
    op, schemas = swagger(g)
    schemas[g]['required'] = ['password']
    monkeypatch.setattr(c.native, 'read_operation_contract', AsyncMock(return_value=(op, schemas)))
    post = AsyncMock()
    monkeypatch.setattr(c.native, 'request', post)
    def query():
        return run(c.request_catalog_selection_values(g, 'WhereUsedConfig', maintenance=True))
    assert 'error' in query()
    post.assert_not_awaited()
    del schemas[g]['required']
    for raw in ['HTTP 400 secret', '{"WhereUsedConfig":{"SelectionValuesEx":[{"Name":"secret"}]}}',
                '{"WhereUsedConfig":{"SelectionValuesEx":[]},"WhereUsedConfig":{"SelectionValuesEx":[]}}']:
        post.return_value = raw
        result = query()
        assert 'error' in result and 'secret' not in str(result)


def test_ledger_matches_registered_routes():
    from agent.llm_client import register_tools
    from scripts import validate_modeling_p5_25 as review
    ledger = review.audit.load_rows(review.LEDGER)
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in ledger}
    assert len(baseline) == len(ledger) == 248
    assert set(baseline.values()).isdisjoint(review.audit.ENTRY)
    rows, report = review.reconcile(review.audit.Mapper(asyncio.run(register_tools())), baseline)
    historical = [list(r.values()) for r in ledger]
    assert len(rows) == len(historical)
    for current, original in zip(rows, historical):
        assert current[:4] == original[:4]
        if current[2] == 'delete' and current[0] in review.deletion.dependencies.ENTITIES | review.deletion.guarded.ENTITIES | c.typed_delete.ROUTES:
            assert current[4:6] == ['参数匹配', 'delete_catalog_item']
        elif c.typed.choices(current[0],current[2]):
            assert current[4:6]==['参数匹配',current[2]+'_catalog_item']
        elif current[0] == 'DataCollectionDefs' and current[2] in ('create', 'update', 'revise'):
            assert current[4:6] == ['参数匹配', current[2]+'_catalog_item']
        elif original[4] not in review.audit.ENTRY and current[2] in (
                'get','list','count','selection_values','service_create','service_download','upload'):
            assert current[4] in review.audit.ENTRY and current[5]
        elif current[2] not in ('event', 'advanced', 'native_update'):
            assert current == original
    assert report['covered'] >= 3604 and report['remaining'] <= 232
    assert {(r[0], r[2]) for r in historical if r[4] in review.audit.ENTRY} == (
        {(g, 'selection_values') for g in choices.FIELDS} | {(g, 'delete') for g in review.DELETE})


def test_delete_joins():
    sql = deletion.sql('ContainerDefectReasons')
    assert 'd.[DefectReasonId]' in sql and 'FROM [ContainerDefectReason]' in sql
    assert 'ContainerDefectHistoryDetail.ReasonCodeId' in deletion.LINKS['ContainerDefectReasons']
    assert {'ES_Settings.ES_DefaultReworkReasonId', 'TxnDetails.ReworkReasonId',
            'MoveHistory.ReworkReasonId'} <= set(deletion.LINKS['ReworkReasons'])
    assert 'KPIEntry.KPIMatrixId' in deletion.LINKS['KPIMatrixs']
