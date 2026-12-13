import asyncio
import json
from typing import get_args
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_10 as audit
from tools import catalog_modeling as catalog, catalog_context_choices as c

ID = '1234567890ABCDEF'
PARENT = {'parentDataObject': {'instanceId': ID}}


def run(group, expr=None, fields=None, maintenance=True):
    return json.loads(asyncio.run(catalog.request_catalog_selection_values(
        group, expr or c.FIELDS[group], fields, maintenance)))


@pytest.fixture
def http(monkeypatch):
    contract, post, parent = AsyncMock(), AsyncMock(), AsyncMock(return_value={'Name': 'P', 'InstanceID': ID})
    monkeypatch.setattr(c.native, 'read_operation_contract', contract)
    monkeypatch.setattr(c.native, 'request', post)
    monkeypatch.setattr(c.ReadContext, 'get', parent)

    def setup(group):
        expr = c.FIELDS[group]
        name = expr.split('.')[-1]
        key = name[0].lower() + name[1:]
        def ref(typ):
            return {'$ref': '#/components/schemas/' + typ}
        props = {'objectToChange': ref('SubentityRef'), 'parentDataObject': ref('NamedObjectRef')}
        schemas = {'NamedObjectRef': {'properties': {'instanceId': {}}}}
        if '.' in expr:
            props['objectChanges'] = ref('DelegationTaskEntity')
            schemas['DelegationTaskEntity'] = {'properties': {key: ref('NamedObjectRef')}}
        else:
            props[key] = ref('RevisionedObjectRef' if expr in c.VERSIONED else 'NamedObjectRef')
        schema = {'type': 'object', 'properties': props, 'required': list(c.REQUIRED.get(expr, []))}
        op = {'requestBody': {'content': {'application/json': {'schema': schema}}},
              'parameters': [{'in': 'query', 'name': 'selectionValuesExpression'}]}
        contract.return_value = op, schemas
        row = {'InstanceID': ID, 'Name': 'A', 'Revision': '1', 'LastEditedBy': 'hidden', 'Description': 'hidden'}
        data = {name: {'SelectionValuesEx': [row], 'RecordCount': 1}}
        post.return_value = json.dumps({'ObjectChanges': data} if '.' in expr else data)
        return schema, post, parent
    return setup


@pytest.mark.parametrize('group', sorted(c.FIELDS))
def test_only_declared_reference(group, http):
    _, post, parent = http(group)
    data = run(group)
    expr = c.FIELDS[group]
    assert audit.check(json.dumps(data), expr) == '有候选'
    assert ('Revision' in str(data)) == (expr in c.VERSIONED)
    assert 'hidden' not in str(data)
    parent.assert_not_awaited()
    post.assert_awaited_once_with('POST', f'/api/{group}/RequestSelectionValues', body={},
                                 params={'selectionValuesExpression': expr}, response_formatter=c.raw_json)


@pytest.mark.parametrize('group', sorted(c.PARENTS))
def test_verify_parent(group, http):
    _, post, parent = http(group)
    assert 'error' not in run(group, fields=PARENT)
    parent.assert_awaited_once_with(c.PARENTS[group], ID, params={'$select': 'InstanceID,Name'})
    assert post.await_args.kwargs['body'] == PARENT
    parent.return_value = {'Name': 'P', 'InstanceID': 'F' * 16}
    assert 'error' in run(group, fields=PARENT)
    parent.side_effect = ValueError('hidden')
    assert 'hidden' not in str(run(group, fields=PARENT))
    post.assert_awaited_once()


@pytest.mark.parametrize('group', sorted(c.FIELDS))
def test_no_unreviewed_form_or_implicit_retry(group, http):
    schema, post, parent = http(group)
    assert 'error' in run(group, maintenance=False)
    assert 'error' in run(group, 'Employee')
    for body in ({'user': 'hidden'}, {'parentDataObject': {'instanceId': ID, 'role': 'hidden'}},
                 {'parentDataObject': {'instanceId': '0' * 16}}):
        assert 'error' in run(group, fields=body)
    if group not in c.PARENTS:
        assert 'error' in run(group, fields=PARENT)
    schema['required'].append('newContext')
    assert 'error' in run(group)
    post.assert_not_awaited()
    parent.assert_not_awaited()


@pytest.mark.parametrize('bad', ['❌ HTTP 400 hidden', '{}', '{"Role":{},"role":{}}',
                                 '{"Role":{"SelectionValuesEx":[{"Name":"hidden"}]}}',
                                 '{"Role":{"SelectionValuesEx":[],"RowCount":3}}'])
def test_not_empty_on_failure(http, bad):
    _, post, _ = http('EmployeeRoleMaint')
    post.return_value = bad
    result = run('EmployeeRoleMaint')
    assert 'error' in result and 'hidden' not in str(result)
    post.assert_awaited_once()


def test_scope_and_missing_revision():
    assert set(get_args(c.Service)) == set(c.FIELDS)
    assert len(c.FIELDS) == 8
    with pytest.raises(ValueError):
        c.project({'MaintenanceReq': {'SelectionValuesEx': [{'Name': 'x', 'InstanceId': ID}]}}, 'MaintenanceReq')
    assert audit.check('{"TrainingRequirement":{"SelectionValuesEx":[]}}', 'TrainingRequirement') == '空候选'
    assert audit.check('{"Role":{"SelectionValuesEx":[],"RecordCount":1}}', 'Role') == '候选分页'
