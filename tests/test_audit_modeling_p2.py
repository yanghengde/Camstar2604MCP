import asyncio
import json

import httpx
import pytest

from scripts import audit_modeling_p2 as p2
from tools import catalog_modeling, collection_modeling, factory_modeling, resource_operations


def test_identical_counts_are_not_identity_evidence():
    diff = p2.compare({'A', 'B'}, [{'B'}, {'C'}])
    assert diff['parent_only'] == diff['children_only'] == 1
    assert p2.compare({'A'}, [{'A'}, {'A'}])['duplicate_memberships'] == 1


@pytest.mark.parametrize('doc,count', [
    ({'value': [], '@odata.nextLink': 'more'}, 0),
    ({'value': [{'InstanceID': 'abc'}]}, 1),
    ({'value': [{'InstanceID': 'a' * 16}, {'InstanceID': 'A' * 16}]}, 2),
    ({'value': []}, 1), ({'value': []}, False), ({'value': [], 'ErrorCode': 400}, 0),
])
def test_incomplete_or_ambiguous_data_not_compared(doc, count):
    with pytest.raises(ValueError):
        p2.identities(doc, count)


def test_detail_requires_identity_and_complete_nested_rows():
    with pytest.raises(ValueError):
        p2.verify_detail({'InstanceID': 'B'}, 'A')
    with pytest.raises(ValueError):
        p2.verify_detail({'InstanceID': 'A', 'TxnMap': [{'Items@odata.nextLink': 'more'}]}, 'A')


def test_audit_get_only_no_identifiers_or_server_errors_in_output():
    key = '0123456789ABCDEF'

    def handler(request):
        assert request.method == 'GET'
        path = request.url.path
        if path.endswith('/swagger/Resources/swagger.json'):
            return httpx.Response(200, json={'info': {'title': 'ResourceEntity'},
                'paths': {'/api/Resources/{key}': {'delete': {}}},
                'components': {'schemas': {'ResourceEntity': {'properties': {'name': {}}}}}})
        if path.endswith('/Resources/$count'):
            return httpx.Response(200, json=1)
        if path.endswith('/Resources'):
            return httpx.Response(200, json={'value': [{'InstanceID': key}]})
        if path.endswith('/Resources/' + key):
            return httpx.Response(200, json={'InstanceID': key, 'ParentResource': None,
                'ChildResources': [{'Name': 'private'}], 'PMStatus': []})
        return httpx.Response(403, text='private')

    async def run():
        async with httpx.AsyncClient(base_url='https://mock.invalid/Modeling/',
                                     transport=httpx.MockTransport(handler)) as client:
            return await p2.audit(client)

    report = asyncio.run(run())
    assert not report['complete'] and report['failures']['ResourceMaint'] == '403'
    assert report['Resources']['nonempty']['ChildResources'] == 1
    assert key not in json.dumps(report) and 'private' not in json.dumps(report)


def test_authorization_failure_keeps_status_but_no_identity():
    response = httpx.Response(400, json={'Details': [{'Message': 'User X is not authorized to perform the service Y'}]})
    assert p2.failure_label(response) == '400:service_authorization_denied'
    assert p2.failure_label(httpx.Response(400, text='invalid field')) == '400'


def test_no_generic_write_or_maintenance_backdoor():
    for entity in ('Resources', 'DataCollectionDefs'):
        for operation in ('create', 'update', 'revise', 'delete'):
            with pytest.raises(ValueError):
                catalog_modeling._route(entity, operation)
        with pytest.raises(ValueError):
            factory_modeling._entity_path(entity)
    assert not set(p2.SERVICES).intersection(catalog_modeling.EntityService.values())
    with pytest.raises(ValueError):
        asyncio.run(resource_operations.master({'resource_name': 'demo', 'action': 'delete', 'changes': {}}))
    for action in ('create', 'update', 'revise', 'delete'):
        with pytest.raises(ValueError):
            asyncio.run(collection_modeling.build_definition('base', action, 'demo', '1', {}))


def test_registered_boundaries():
    from agent.llm_client import register_tools
    from core.tool_catalog import TOOL_POLICIES

    tools = {t['function']['name']: t['function']['parameters']['properties']
             for t in asyncio.run(register_tools())}
    assert set(tools['prepare_resource_change']['action']['enum']) == {'create', 'update'}
    assert set(tools['prepare_data_collection_definition']['kind']['enum']) == {'user', 'point'}
    for name in ('execute_resource_change', 'execute_data_collection_change'):
        assert TOOL_POLICIES[name].always_confirm
    for name in ('delete_catalog_item', 'delete_factory_modeling_object', 'perform_catalog_maintenance_event'):
        schema = json.dumps(tools[name]['entity'])
        assert ('"Resources"' in schema) == (name=='delete_catalog_item')
        assert ('"DataCollectionDefs"' in schema) == (name=='delete_catalog_item')
