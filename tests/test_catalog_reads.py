import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.tool_routing import select_tools
from core.catalog_reads import READ_ENTITIES, REFERENCE_READS, VERSIONED
from tools import catalog_modeling as catalog, catalog_reads, process_context

ID = '0000000000000001'


def run(coro):
    return json.loads(asyncio.run(coro))


def sample(entity):
    row = {k: None for k in catalog_reads.fields(entity, True)}
    row.update(InstanceID=ID, Name="A'B", Password='secret', DBPassword='secret', SummarySQL='secret')
    if entity in VERSIONED:
        row.update(Revision='1', IsRevOfRcd=False)
    return row


@pytest.fixture
def http(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(process_context, 'request', mock)
    return mock


@pytest.mark.parametrize('entity', sorted(READ_ENTITIES | REFERENCE_READS))
def test_projected_reads_only(entity, http):
    row = sample(entity)
    page = json.dumps({'value': [row]})
    http.side_effect = [page, page, json.dumps(row), json.dumps(row)]
    first = run(catalog.list_catalog_items(entity))
    assert first['complete'] and first['rows'][0]['InstanceID'] == ID
    assert set(first['rows'][0]) == set(catalog_reads.fields(entity))
    named = run(catalog.get_catalog_item(entity, name=row['Name'], revision=row.get('Revision')))
    keyed = run(catalog.get_catalog_item(entity, instance_id=ID))
    assert keyed == named and keyed['complete']
    assert set(keyed['data']) == set(catalog_reads.fields(entity, True))
    assert 'secret' not in str((named, first))
    for i, call in enumerate(http.await_args_list):
        path = f'/api/{entity}' + ('/' + ID if i >= 2 else '')
        assert call.args == ('GET', path)
        assert call.kwargs['params']['$select'] == ','.join(catalog_reads.fields(entity, i >= 2))
    assert http.await_args_list[1].kwargs['params']['$filter'] == (
        "Name eq 'A''B'" + (" and Revision eq '1'" if entity in VERSIONED else ''))
    assert entity not in catalog.EntityService
    for op in ('revise', 'delete'):
        if op == 'revise' and entity == 'isImages':
            assert catalog._route(entity, op) == ('PATCH', '/api/isImages')
            continue
        if op == 'delete' and entity in catalog.catalog_deletion.ENABLED:
            assert catalog._route(entity, op) == ('DELETE', f'/api/{entity}/{{key}}')
            continue
        with pytest.raises(ValueError):
            catalog._route(entity, op)


def test_next_page_and_ambiguous_target(http):
    row = sample('Occupations')
    http.return_value = json.dumps({'value': [row], '@odata.nextLink': 'secret'})
    page = run(catalog.list_catalog_items('Occupations', offset=5))
    assert page['has_more'] and not page['complete'] and page['next_offset'] == 6
    assert 'error' in run(catalog.get_catalog_item('Occupations', name=row['Name']))
    assert http.await_count == 2


def test_invalid_inputs_do_not_send(http):
    for args in [dict(entity='Bills', name='X'), dict(entity='Applications', revision='1', name='X'),
                 dict(entity='Occupations', instance_id='0' * 16), dict(entity='UserCodes', instance_id='../'),
                 dict(entity='AIServers', instance_id=ID, detail_fields=['DBPassword']),
                 dict(entity='FTPTransports', instance_id=ID, include_details=True)]:
        assert 'error' in run(catalog.get_catalog_item(**args))
    for args in (dict(offset=-1), dict(limit=101), dict(revision='1')):
        assert 'error' in run(catalog.list_catalog_items('Applications', **args))
    http.assert_not_awaited()


def test_fail_closed_identity_and_projection(http):
    row = sample('Bills')
    for patch in [dict(InstanceID='1' * 16), dict(Name='other'), dict(Revision='2'),
                  dict(Description={'Password': 'secret'})]:
        http.return_value = json.dumps({**row, **patch})
        result = run(catalog.get_catalog_item('Bills', instance_id=ID, name=row['Name'], revision='1'))
        assert 'error' in result and 'secret' not in str(result)
    for data in [{'value': [row, row]}, {'value': [{}]}, {'value': [], '@odata.nextLink': 'secret'}]:
        http.return_value = json.dumps(data)
        assert 'error' in run(catalog.list_catalog_items('Bills'))


@pytest.mark.parametrize('message,hint', [
    ('Non-persistent field 2424886', '2424886'), ('not authorized to perform the service', '权限不足'),
    ('unexpected response', 'HTTP 400')])
def test_error_redaction(http, message, hint):
    http.return_value = '❌ HTTP 400 Error\nResponse: secret ' + message
    result = run(catalog.list_catalog_items('AIServers'))
    assert hint in result['error'] and 'secret' not in str(result) and 'rows' not in result


def test_registration_routing():
    assert len(READ_ENTITIES) == 51 and len(VERSIONED & READ_ENTITIES) == 4
    names = {'list_catalog_items', 'get_catalog_item', 'count_catalog_items', 'request_catalog_selection_values'}
    tools = [{'function': {'name': n}} for n in names]
    for text in ('SampleTests 选择值', 'DelegationReasonCodes 总数', '查看职业目录', '查询优先级代码', *READ_ENTITIES, *REFERENCE_READS):
        selected = select_tools(tools, [{'role': 'user', 'content': text}])
        assert names <= {t['function']['name'] for t in selected}, text
