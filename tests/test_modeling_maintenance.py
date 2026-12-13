import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, modeling_maintenance, operation_maintenance, process_context, spec_maintenance


ID = '00000000000000ab'


def model(**fields):
    return {'type': 'object', 'properties': fields}


def ref(name):
    return {'$ref': f'#/components/schemas/{name}'}


def endpoint(method, schema, params=None):
    return {method: {'parameters': params or [], 'requestBody': {
        'content': {'application/json': {'schema': ref(schema)}},
    }}}


@pytest.fixture(params=[spec_maintenance, operation_maintenance], ids=['spec', 'operation'])
def module(request):
    return request.param


def tool(module, name):
    return getattr(module, name.format(domain=module.SERVICE.result_prefix))


@pytest.fixture
def camstar(monkeypatch, module):
    service = module.SERVICE
    base = f'/api/{service.name}'
    entity_schema = 'SpecEntity' if service.revisioned else 'OperationEntity'
    ref_schema = 'RevisionedObjectRef' if service.revisioned else 'NamedObjectRef'
    string = {'type': 'string'}
    schemas = {
        service.name: model(objectToChange=ref(ref_schema), objectChanges=ref(entity_schema),
                            comments=string, password=string),
        entity_schema: model(description=string, displayName={**string, 'readOnly': True}),
        ref_schema: model(name=string, instanceId=string),
        'EventToPerform': model(eventName=string, parameters={'type': 'array', 'items': ref('QueryParameter')}),
        'QueryParameter': model(name=string, value=string),
        'PerformEventModel': model(event=ref('EventToPerform')),
        f'{service.name}PerformEventWithKeyModel': model(event=ref('EventToPerform'), data=ref(service.name)),
        f'{service.name}AdvancedPerformEventModel': model(
            firstEvent=ref('EventToPerform'), secondEvent=ref('EventToPerform'),
            beforeEventData=ref(service.name), afterEventData=ref(service.name),
        ),
    }
    if service.revisioned:
        schemas[ref_schema]['properties'].update(revision=string, useROR={'type': 'boolean'})
    paths = {
        f'{base}/PerformEvent': endpoint('post', 'PerformEventModel'),
        f'{base}/AdvancedPerformEvent': endpoint('post', f'{service.name}AdvancedPerformEventModel'),
        f'{base}/RequestSelectionValues': endpoint(
            'post', service.name, [{'name': 'selectionValuesExpression', 'in': 'query'}],
        ),
    }
    for key in ('/{key}', '({key})'):
        path = base + key
        paths[path] = endpoint('put', service.name)
        paths[path + '/PerformEvent'] = endpoint('post', f'{service.name}PerformEventWithKeyModel')
        paths[path + '/AdvancedPerformEvent'] = endpoint('post', f'{service.name}AdvancedPerformEventModel')
    spec = {'paths': paths, 'components': {'schemas': schemas}}

    async def dispatch(method, path, **kwargs):
        if (method, path) == ('GET', f'/swagger/{service.name}/swagger.json'):
            return json.dumps(spec)
        assert path.startswith(base)
        return '{"ok":true}'

    http = AsyncMock(side_effect=dispatch)
    target = {'Name': 'Target-1', 'InstanceID': ID}
    key = {'instance_id': ID, 'expected_name': target['Name']}
    if service.revisioned:
        target['Revision'] = key['expected_revision'] = 'A'
    read = AsyncMock(return_value=json.dumps(target))
    monkeypatch.setattr(modeling_maintenance, 'request', http)
    monkeypatch.setattr(process_context, 'request', read)
    return http, read, base, target, key


def run(coro):
    return json.loads(asyncio.run(coro))


def test_startup_registers_maintenance_tools(module):
    from agent.llm_client import register_tools

    tools = {tool['function']['name'] for tool in asyncio.run(register_tools())}
    domain = module.SERVICE.result_prefix
    read = {f'get_{domain}_maintenance_contract', f'request_{domain}_maintenance_selection_values'}
    writes = {f'update_{domain}_maintenance', f'perform_{domain}_maintenance_event',
              f'perform_{domain}_maintenance_advanced_event'}
    assert read | writes <= tools
    for name in read | writes:
        assert get_tool_func(name) is getattr(module, name)
        assert TOOL_POLICIES[name].group == domain
        assert TOOL_POLICIES[name].always_confirm == (name in writes)
        assert TOOL_POLICIES[name].effect == ('update' if name in writes else 'read')


@pytest.mark.parametrize('key_format,segment', [('path', '/' + ID), ('odata', f"('{ID}')")])
@pytest.mark.parametrize('operation,suffix,method', [
    ('update', '', 'PUT'), ('event', '/PerformEvent', 'POST'),
    ('advanced', '/AdvancedPerformEvent', 'POST'),
])
def test_keyed_routes(camstar, module, key_format, segment, operation, suffix, method):
    http, read, base, target, key = camstar
    arguments = {**key, 'key_format': key_format}
    body = {'ObjectToChange': {'Name': target['Name']}}
    if module.SERVICE.revisioned:
        body['ObjectToChange']['Revision'] = target['Revision']
    if operation == 'update':
        result = run(tool(module, 'update_{domain}_maintenance')(fields=body, **arguments))
        data = http.call_args.kwargs['body']
    elif operation == 'event':
        result = run(tool(module, 'perform_{domain}_maintenance_event')('ExampleEvent', fields=body, **arguments))
        data = http.call_args.kwargs['body']['data']
    else:
        result = run(tool(module, 'perform_{domain}_maintenance_advanced_event')(
            'ExampleEvent', second_event_name='SecondEvent', before_event_data=body, **arguments,
        ))
        data = http.call_args.kwargs['body']['beforeEventData']
        assert http.call_args.kwargs['body']['secondEvent'] == {'eventName': 'SecondEvent'}
    expected = {k.lower(): v for k, v in body['ObjectToChange'].items()}
    if operation != 'update':
        expected['instanceId'] = ID
        if module.SERVICE.revisioned:
            expected['useROR'] = False
    assert data == {'objectToChange': expected}
    path = base + segment + suffix
    assert http.call_args.args == (method, path)
    assert result['route'] == path
    assert result[f'{module.SERVICE.result_prefix}_after'] == target
    assert [call.args for call in read.call_args_list] == [('GET', f'/api/{module.SERVICE.entity}/{ID}')] * 2


def test_collection_routes_and_selection(camstar, module):
    http, read, base, _, _ = camstar
    event = {'eventName': 'ExampleEvent', 'parameters': [{'name': 'mode', 'value': 'test'}]}
    run(tool(module, 'perform_{domain}_maintenance_event')('ExampleEvent', event['parameters']))
    assert http.call_args.args == ('POST', f'{base}/PerformEvent')
    assert http.call_args.kwargs['body'] == {'event': event}
    run(tool(module, 'perform_{domain}_maintenance_advanced_event')(second_event_name='ExampleEvent'))
    assert http.call_args.args == ('POST', f'{base}/AdvancedPerformEvent')
    assert http.call_args.kwargs['body'] == {'secondEvent': {'eventName': 'ExampleEvent'}}
    selection = tool(module, 'request_{domain}_maintenance_selection_values')
    assert run(selection('ObjectToChange', {'Comments': 'sample'})) == {'ok': True}
    assert http.call_args.args == ('POST', f'{base}/RequestSelectionValues')
    assert http.call_args.kwargs['params'] == {'selectionValuesExpression': 'ObjectToChange'}
    assert http.call_args.kwargs['body'] == {'comments': 'sample'}
    contract = run(tool(module, 'get_{domain}_maintenance_contract')('perform_event', schema_name='EventToPerform'))
    assert 'eventName' in contract['schema']['properties']
    read.assert_not_awaited()


def test_rejects_unsafe_or_unverifiable_inputs_before_mutation(camstar, module):
    http, _, _, _, key = camstar
    update = tool(module, 'update_{domain}_maintenance')
    event = tool(module, 'perform_{domain}_maintenance_event')
    different_target = {'revision': 'B'} if module.SERVICE.revisioned else {'name': 'Another Operation'}
    calls = [
        update(fields={'objectToChange': different_target}, **key),
        update(fields={'objectChanges': {'displayName': 'Read-only'}}, **key),
        update(fields={'password': 'placeholder'}, **key),
        event('ExampleEvent', [{'name': 'Password', 'value': 'placeholder'}]),
        event('ExampleEvent', fields={'comments': 'no keyed data'}),
        event('ExampleEvent', **{**key, 'expected_name': 'Wrong'}),
    ]
    for call in calls:
        assert run(call)['submission_state'] == 'not_submitted'
    assert all(call.args[0] == 'GET' for call in http.call_args_list)
