import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from core.tool_catalog import TOOL_POLICIES
from tools import catalog_modeling as catalog, get_tool_func, process_context


ID = '00000000000000ab'


def run(coro):
    return json.loads(asyncio.run(coro))


def test_catalog_registration_and_routing():
    tools = asyncio.run(register_tools())
    names = {item['function']['name'] for item in tools}
    expected = {
        'list_catalog_items', 'get_catalog_item', 'get_catalog_contract', 'count_catalog_items',
        'request_catalog_selection_values', 'create_catalog_item', 'update_catalog_item',
        'delete_catalog_item', 'revise_catalog_item', 'update_catalog_maintenance',
        'perform_catalog_maintenance_event',
    }
    assert expected <= names
    assert all(get_tool_func(name) is getattr(catalog, name) for name in expected)
    assert TOOL_POLICIES['delete_catalog_item'].effect == 'delete'
    for name in expected:
        policy = TOOL_POLICIES[name]
        assert policy.always_confirm == (policy.effect != 'read')
    selected = select_tools(tools, [{'role': 'user', 'content': '修改产品族配置'}])
    assert 'update_catalog_item' in {item['function']['name'] for item in selected}
    for entity in catalog.business.SERVICES:
        selected = select_tools(tools, [{'role': 'user', 'content': f'维护 {entity}'}])
        assert 'update_catalog_item' in {item['function']['name'] for item in selected}
    selected = select_tools(tools, [{'role': 'user', 'content': '维护审批模板和决策清单'}])
    assert 'update_catalog_item' in {item['function']['name'] for item in selected}
    selected = select_tools(tools, [{'role': 'user', 'content': '维护 NCRFailureCodes 和阶段模板'}])
    assert {'update_catalog_item', 'get_quality_reference_details'} <= {
        item['function']['name'] for item in selected
    }
    for entity in catalog.change.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names
    for entity in catalog.spc.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item', 'get_quality_reference_details'} <= names
    reason_prompts = ('组件缺陷原因', '局部返工原因组', '容器缺陷原因组', '返工原因组', '移除差异原因')
    for entity in [*catalog.site_policy.SERVICES, *reason_prompts]:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names
        if entity in reason_prompts:
            assert {'list_production_reasons', 'list_catalog_items', 'get_catalog_item'} <= names
    for entity in catalog.equipment_status.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names
    for entity in catalog.training_status.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names
    for entity in catalog.query_report.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names
    for entity in catalog.facility.SERVICES:
        names = {item['function']['name'] for item in select_tools(tools, [
            {'role': 'user', 'content': f'维护 {entity}'},
        ])}
        assert {'get_catalog_contract', 'update_catalog_item'} <= names


def test_site_requires_alias_and_never_returns_password(monkeypatch):
    schema = {'type': 'object', 'required': ['name', 'url', 'user', 'password'],
              'properties': {'name': {'type': 'string'}, 'url': {'type': 'string'},
                             'user': {'type': 'object', 'properties': {'name': {'type': 'string'}}},
                             'password': {'type': 'string'}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    create_contract = ('POST', '/api/Sites', op, {})
    fields = {'name': 'Remote', 'url': 'https://site.example/Modeling', 'user': {'name': 'Operator'}}
    with pytest.raises(ValueError, match='password_secret'):
        catalog._body('Sites', fields, create_contract, require_fields=True)
    with pytest.raises(ValueError, match='口令'):
        catalog._body('Sites', {**fields, 'password': 'plaintext'}, create_contract, require_fields=True)
    assert catalog._body('Sites', fields, create_contract, require_fields=True, password_secret='REMOTE') == fields

    row = dict.fromkeys(catalog.facility.SITE_FIELDS)
    row.update(InstanceID=ID, Name='Remote', URL=fields['url'], Password='write-only-value')
    reads = AsyncMock(return_value=json.dumps(row))
    write = AsyncMock(return_value='{"Password":"echoed-password"}')
    monkeypatch.setattr(process_context, 'request', reads)
    monkeypatch.setattr(catalog.spc, 'submit_with_password', write)
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/Sites/{key}', op, {})))
    result = run(catalog.update_catalog_item('Sites', ID, 'Remote', {}, password_secret='REMOTE'))
    assert result['submission_state'] == 'acknowledged' and not result['credential_readback_verified']
    assert result['readback']['URL'] == fields['url']
    assert 'password' not in json.dumps(result).lower()
    assert 'Password' not in reads.await_args.kwargs['params']['$select']
    assert write.await_args.kwargs['password_prefix'] == 'CAMSTAR_SITE_PASSWORD_'


def test_notification_targets_require_exact_persisted_type_for_delete(monkeypatch):
    from tools import production_reporting

    rows = AsyncMock(return_value=[])
    keyed_read = AsyncMock()
    submit = AsyncMock()
    monkeypatch.setattr(production_reporting, 'query_rows', rows)
    monkeypatch.setattr(catalog.ReadContext, 'get', keyed_read)
    monkeypatch.setattr(catalog, '_submit', submit)
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('DELETE', '/api/NotificationTargets/{key}', {}, {})))

    result = run(catalog.delete_catalog_item('NotificationTargets', ID, 'Email definition'))
    assert '指定通知类型' in result['error']
    assert 'CDOTypeId=6918' in rows.await_args.args[0]
    assert 'NotificationTargetId=' in rows.await_args.args[0]
    keyed_read.assert_not_awaited()
    submit.assert_not_awaited()


def test_regulatory_agency_resolves_page_flow_and_map_references(monkeypatch):
    lookup = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', lookup)
    row = {'regulatoryReportType': {'name': 'Incident'}, 'reportMappingConfig': {'name': 'Incident mapping'},
           'submissionPeriod': 15}
    body = {'decisionTreePageFlow': {'name': 'Reporting'}, 'regulatoryReportMap-Expanded': [
        {'listItemAction': 'add', 'value': row},
    ]}
    asyncio.run(catalog._check_catalog_references('RegulatoryAgencies', body))
    assert [call.args[1] for call in lookup.await_args_list] == [
        'UIPageFlows', 'RegulatoryReportTypes', 'ReportMappingConfigs',
    ]
    assert row['reportMappingConfig']['instanceId'] == ID


def test_query_definition_does_not_use_inherited_keyed_route_for_wrong_type(monkeypatch):
    from tools import production_reporting

    rows = AsyncMock(return_value=[])
    keyed_read = AsyncMock()
    submit = AsyncMock()
    monkeypatch.setattr(production_reporting, 'query_rows', rows)
    monkeypatch.setattr(catalog.ReadContext, 'get', keyed_read)
    monkeypatch.setattr(catalog, '_submit', submit)
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('DELETE', '/api/UserQueries/{key}', {}, {})))

    detail = run(catalog.get_catalog_item('OnlineQuerySetups', instance_id=ID))
    deleted = run(catalog.delete_catalog_item('UserQueries', ID, 'Online definition'))
    assert '指定查询类型' in detail['error'] and '指定查询类型' in deleted['error']
    assert 'CDOTypeId=4751422' in rows.await_args_list[0].args[0]
    assert 'CDOTypeId=7068' in rows.await_args_list[1].args[0]
    keyed_read.assert_not_awaited()
    submit.assert_not_awaited()


def test_query_definition_validates_new_text_without_touching_existing_query():
    schema = {'properties': {'queryText': {'type': 'string'}, 'description': {'type': 'string'}},
              'type': 'object'}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    for entity in catalog.query_report.QUERY_TYPES:
        contract = ('PUT', f'/api/{entity}/{{key}}', op, {})
        assert catalog._body(entity, {'Description': 'Updated'}, contract) == {'description': 'Updated'}
        fields = {'QueryText': 'SELECT ID FROM Sample WHERE ID = @ID'}
        assert catalog._body(entity, fields, contract) == {'queryText': fields['QueryText']}
        with pytest.raises(ValueError, match='one SELECT'):
            catalog._body(entity, {'queryText': 'SELECT 1; UPDATE Sample SET ID = 1'}, contract)


def test_history_view_display_fields_keep_order_and_require_create_fields():
    detail = {'name': 'Primary', 'uiFields': ['Container', 'Status']}
    catalog._validate_history_view_detail(detail, adding=True)
    actual = {'Name': 'Primary', 'UIFields': ['Container', 'Status']}
    assert catalog._catalog_detail_matches(actual, detail)
    assert not catalog._catalog_detail_matches({**actual, 'UIFields': ['Status', 'Container']}, detail)
    with pytest.raises(ValueError, match='name 和 uiFields'):
        catalog._validate_history_view_detail({'name': 'Primary'}, adding=True)


def test_training_record_status_permission_matches_native_enum(monkeypatch):
    entity = 'TrainingRecordStatuses'
    schema = {'type': 'object', 'required': ['name', 'permission'],
              'properties': {'name': {'type': 'string'}, 'permission': {'type': 'integer'}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    contract = ('POST', '/api/' + entity, op, {})
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=contract))
    values = run(catalog.get_catalog_contract(entity, 'create'))['permission_values']
    assert values == {'Allow': 1, 'Disallow': 2, 'AllowWithESig': 3}
    for value in values.values():
        assert catalog._body(entity, {'Name': 'Qualified', 'Permission': value}, contract,
                             require_fields=True) == {'name': 'Qualified', 'permission': value}
    with pytest.raises(ValueError, match='AllowWithESig=3'):
        catalog._body(entity, {'name': 'Qualified', 'permission': 9}, contract, require_fields=True)


def test_resource_status_code_group_resolves_explicit_status_subtypes(monkeypatch):
    lookup = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', lookup)
    fields = {'entries': [
        {'name': 'Available'},
        {'name': 'Scale Ready', 'cdoTypeName': 'ScaleStatusCode'},
        {'name': 'Carrier Ready', 'cdoTypeName': 'CarrierStatusCode'},
    ]}
    asyncio.run(catalog._check_catalog_references('ResStatusCodeGroups', fields))
    assert [call.args[1] for call in lookup.await_args_list] == [
        'ResourceStatusCodes', 'ScaleStatusCodes', 'CarrierStatusCodes',
    ]
    assert all(row['instanceId'] == ID for row in fields['entries'])


def test_scale_status_code_binds_reason_group_and_explicit_scale_reasons(monkeypatch):
    resolve = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    payload = {'availability': 1, 'resourceStatusReasons': {'name': 'Group'}, 'statusReasons-Expanded': [{
        'listItemAction': 'add', 'value': {'name': 'Calibrated', 'cdoTypeName': 'ScaleStatusReason'},
    }]}
    catalog._validate_equipment_fields('ScaleStatusCodes', payload)
    asyncio.run(catalog._check_catalog_references('ScaleStatusCodes', payload))
    assert [call.args[1] for call in resolve.await_args_list] == ['ResStatusReasonGroups', 'ScaleStatusReasons']
    assert payload['statusReasons-Expanded'][0]['value']['instanceId'] == ID
    with pytest.raises(ValueError, match='availability'):
        catalog._validate_equipment_fields('ScaleStatusCodes', {'availability': 3})


@pytest.mark.parametrize(('entity', 'existing_tool'), [
    ('AssignedMaintReqMaint', 'prepare_resource_activation'),
    ('ResourceMaintReqMaint', 'prepare_resource_activation'),
    ('MaintClassMaintReqMaint', 'prepare_resource_activation'),
    ('TrainingRecordMaint', 'get_employee_training_records'),
    ('DelegationTaskMaint', 'list_approval_date_delegations'),
])
def test_record_maintenance_only_has_contract_discovery(monkeypatch, entity, existing_tool):
    read = AsyncMock(return_value=json.dumps({'method': 'POST', 'path': '/api/' + entity + '/PerformEvent'}))
    send = AsyncMock()
    monkeypatch.setattr(catalog.native, 'get_contract', read)
    monkeypatch.setattr(catalog, 'request', send)
    result = run(catalog.get_catalog_contract(entity, 'perform_event', keyed=False))
    assert result['write_enabled'] is False and existing_tool in result['support_note']
    service, operation, keyed, *_ = read.await_args.args
    assert (service.name, operation, keyed) == (entity, 'perform_event', False)
    denied = run(catalog.request_catalog_selection_values(entity, maintenance=True))
    assert denied['submission_state'] == 'not_submitted'
    assert entity not in catalog.WRITABLE_CATALOG_ENTITIES
    send.assert_not_awaited()


@pytest.mark.parametrize('entity', ('NumberingRules', 'DynamicNumberingRules'))
def test_numbering_policy_initializes_only_at_create(entity):
    string = {'type': 'string'}
    number = {'type': 'integer'}
    schema = {'type': 'object', 'required': ['name', 'numberingRuleType', 'sequenceLength',
                                           'lastAssignedSequence', 'lastAssignedSequenceHex'],
              'properties': {'name': string, 'prefix': string, 'numberingRuleType': number,
                             'sequenceLength': number, 'lastAssignedSequence': number, 'lastAssignedSequenceHex': string,
                             'lastSequenceValue': number}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    create = ('POST', '/api/' + entity, op, {})
    update = ('PUT', '/api/' + entity + '/{key}', op, {})
    fields = {'name': 'Serial', 'numberingRuleType': 1, 'sequenceLength': 6,
              'lastAssignedSequence': 50, 'lastAssignedSequenceHex': '32'}
    assert catalog._body(entity, fields, create, require_fields=True) == fields
    with pytest.raises(ValueError, match='运行计数'):
        catalog._body(entity, {'prefix': 'NEW', 'lastAssignedSequence': 0}, update, require_fields=True)
    with pytest.raises(ValueError, match='运行计数'):
        catalog._body(entity, {**fields, 'lastSequenceValue': 0}, create, require_fields=True)
    assert catalog._body(entity, {'prefix': 'NEW'}, update, require_fields=True) == {'prefix': 'NEW'}


def test_auto_hold_string_delta_targets_index_and_verifies_replacement(monkeypatch):
    entity = 'ContainerAutoHoldReqs'
    string = {'type': 'string'}
    schema = {'type': 'object', 'properties': {
        'containerList-Expanded': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'index': {'type': 'integer'}, 'listItemAction': string, 'value': string,
        }}},
    }}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    base = {'InstanceID': ID, 'Name': 'Hold match'}
    before = {**base, 'ContainerList': ['Old', 'Keep']}
    after = {**base, 'ContainerList': ['New', 'Keep']}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/ContainerAutoHoldReqs/{key}', op, {})))
    reads = AsyncMock(side_effect=[json.dumps(row) for row in (base, before, base, after)])
    writes = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    monkeypatch.setattr(process_context, 'request', reads)
    monkeypatch.setattr(catalog, 'request', writes)
    changes = {'containerList-Expanded': [{'listItemAction': 'change', 'index': 0, 'value': 'New'}]}
    result = run(catalog.update_catalog_item(entity, ID, 'Hold match', changes))
    assert result['submission_state'] == 'acknowledged' and result['field_checks'] == {'ContainerList': True}
    assert reads.await_args.kwargs['params'] == {'$select': 'InstanceID,Name,ContainerList'}
    assert writes.await_args.args == ('PUT', '/api/ContainerAutoHoldReqs/' + ID)
    assert writes.await_args.kwargs['body'] == changes


def test_container_group_binds_actual_container_and_its_group(monkeypatch):
    group_id = '00000000000000bc'
    container = AsyncMock(return_value=({'Container': {'Name': 'Lot-1', 'InstanceId': ID}}, ID))
    resolve = AsyncMock(return_value={'Name': 'Child', 'InstanceID': group_id, 'Groups': []})
    monkeypatch.setattr(catalog, 'container_state', container)
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    fields = {'entries': [{'name': 'Lot-1', 'instanceId': ID}], 'groups': [{'name': 'Child'}]}
    asyncio.run(catalog._check_catalog_references('ContainerGroups', fields,
                                               {'Name': 'Parent', 'InstanceID': '00000000000000cc'}))
    assert container.await_args.args == ('Lot-1', ID)
    assert all(call.args[0] == 'ContainerGroups' for call in resolve.await_args_list)
    assert fields['groups'][0]['instanceId'] == group_id


def test_loss_reason_group_reuses_quality_reader_for_structural_members(monkeypatch):
    from tools import quality

    root = {'InstanceID': ID, 'Name': 'Loss options'}
    full = {**root, **dict.fromkeys(catalog.site_policy.GROUP_DETAILS.values(), [])}
    reads = AsyncMock(side_effect=[json.dumps(root), json.dumps(full)])
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(quality.get_quality_reference_details('loss_reason_group', instance_id=ID, include_details=True))
    assert result['complete'] and result['data'] == full
    args = reads.await_args.kwargs['params']
    assert args == {'$select': 'InstanceID,Name,Entries,Groups,DefaultForObjectTypes,ResolvedEntries'}


def test_spc_chart_uses_existing_quality_reads_and_controls_remain_contract_only():
    from tools import quality

    def choices(annotation):
        return {option for arg in catalog.get_args(annotation) for option in catalog.get_args(arg)}

    assert quality.REFERENCES['spc_chart'][0] == 'SPCChartDefs'
    assert 'SPCChartDefs' in catalog.WRITABLE_CATALOG_ENTITIES
    assert 'SPCChartDefs' not in choices(catalog.BrowsableEntity) | choices(catalog.DetailEntity)
    assert 'SPCControls' in choices(catalog.CatalogEntity)
    assert 'SPCControls' not in catalog.WRITABLE_CATALOG_ENTITIES


def test_spc_chart_detail_expands_existing_reference_view(monkeypatch):
    from tools import quality

    root = {'InstanceID': ID, 'Name': 'Formal chart'}
    fields = tuple(catalog.spc.COLLECTIONS['SPCChartDefs'].values())
    reads = AsyncMock(side_effect=[json.dumps(root), json.dumps({**root, **dict.fromkeys(fields, [])})])
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(quality.get_quality_reference_details('spc_chart', instance_id=ID, include_details=True))
    assert result['complete'] and all(result['data'][field] == [] for field in fields)
    assert reads.await_args.kwargs['params'] == {'$expand': ','.join(fields)}


def test_spc_chart_rejects_binding_isolated_rule_artifacts(monkeypatch):
    resolve = AsyncMock(return_value={'name': 'CDX-C6-MODEL-T1-RULES', 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    with pytest.raises(ValueError, match='隔离'):
        asyncio.run(catalog._check_catalog_references('SPCChartDefs', {'spcRules': {'instanceId': ID}}))
    assert resolve.await_args.args[1] == 'SPCRules'


def spc_connection_contract(method):
    string = {'type': 'string'}
    schema = {'type': 'object', 'required': ['name', 'dsn', 'username', 'password'],
              'properties': dict.fromkeys(('name', 'dsn', 'username', 'password'), string)}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    path = '/api/SPCConnections' + ('/{key}' if method == 'PUT' else '')
    return method, path, op, {}


def test_spc_connection_requires_alias_and_rejects_raw_password():
    fields = {'Name': 'Engine', 'DSN': 'DataSource', 'Username': 'spc'}
    contract = spc_connection_contract('POST')
    with pytest.raises(ValueError, match='password_secret'):
        catalog._body('SPCConnections', fields, contract, require_fields=True)
    with pytest.raises(ValueError, match='口令'):
        catalog._body('SPCConnections', {**fields, 'Password': 'plaintext'}, contract, require_fields=True)
    result = catalog._body('SPCConnections', fields, contract, require_fields=True, password_secret='ENGINE')
    assert result == {'name': 'Engine', 'dsn': 'DataSource', 'username': 'spc'}


def test_spc_connection_credential_write_uses_verified_transport_and_discards_echo(monkeypatch):
    from contextlib import asynccontextmanager
    import ssl
    import httpx

    sent = AsyncMock(return_value=httpx.Response(200, json={'Password': 'example-password'}))

    @asynccontextmanager
    async def client(**kwargs):
        assert kwargs['verify'].verify_mode == ssl.CERT_REQUIRED
        assert kwargs['verify'].check_hostname and kwargs['follow_redirects'] is False
        yield type('MockClient', (), {'request': sent})()

    monkeypatch.setattr(catalog.spc, 'CAMSTAR_BASE_URL', 'https://testserver/Modeling')
    monkeypatch.setattr(catalog.spc, 'get_headers', lambda: {})
    monkeypatch.setattr(catalog.spc.httpx, 'AsyncClient', client)
    monkeypatch.setenv('CAMSTAR_SPC_CONNECTION_PASSWORD_ENGINE', 'example-password')
    monkeypatch.delenv('CAMSTAR_SPC_CA_FILE', raising=False)
    reply = asyncio.run(catalog.spc.submit_with_password('POST', '/api/SPCConnections', {'name': 'Engine'}, 'ENGINE'))
    assert reply == '{}'
    assert sent.await_count == 1 and sent.await_args.kwargs['json']['password'] == 'example-password'
    with pytest.raises(ValueError, match='别名'):
        asyncio.run(catalog.spc.submit_with_password('POST', '/api/SPCConnections', {}, '../ENGINE'))


def test_spc_connection_results_only_report_noncredential_configuration(monkeypatch):
    metadata = {field: None for field in (*catalog.spc.CONNECTION_PUBLIC_FIELDS, *catalog.spc.CONNECTION_SETTING_FIELDS)}
    metadata.update(InstanceID=ID, Name='Engine', DSN='InternalDSN', Username='LocalUser',
                    SPCApiUrl='https://internal', Password='existing-password')
    reads = AsyncMock(return_value=json.dumps(metadata))
    write = AsyncMock(return_value='{}')
    monkeypatch.setattr(process_context, 'request', reads)
    monkeypatch.setattr(catalog.spc, 'submit_with_password', write)
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=spc_connection_contract('PUT')))
    result = run(catalog.update_catalog_item('SPCConnections', ID, 'Engine', {}, password_secret='ENGINE'))
    assert result['submission_state'] == 'acknowledged' and not result['credential_readback_verified']
    assert result['readback']['configured'] == {'DSN': True, 'Username': True, 'SPCApiUrl': True}
    assert all(value not in json.dumps(result) for value in ('existing-password', 'InternalDSN', 'LocalUser'))
    assert 'Password' not in reads.await_args.kwargs['params']['$select']
    assert write.await_args.args[-1] == 'ENGINE'


def test_change_package_creation_template_resolves_objects_in_correct_catalogs(monkeypatch):
    resolve = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    payload = {
        'packageOwner': {'name': 'Reviewer'}, 'ownerRole': {'name': 'Engineering'},
        'packageType': {'name': 'Process'}, 'packageCreationReason': {'name': 'Change'},
        'packagePriorityCode': {'name': 'Normal'}, 'workflow': {'name': 'Change route', 'revision': 'A'},
        'approvalTemplate': {'name': 'Approval'}, 'collaboratorTemplate': {'name': 'Collaborators'},
        'sourceSystem': {'name': 'Source'}, 'targetSystems-Expanded': [
            {'listItemAction': 'add', 'value': {'name': 'Target'}},
        ],
    }
    asyncio.run(catalog._check_catalog_references('PackageCreationTemplates', payload))
    observed = {call.args[2]['name']: call.args[1] for call in resolve.await_args_list}
    assert observed == {
        'Reviewer': 'Employees', 'Engineering': 'Roles', 'Process': 'PackageTypes',
        'Change': 'ChangePackageReasons', 'Normal': 'ChangePackagePriorities', 'Change route': 'ChangeMgtWorkflows',
        'Approval': 'ApprovalSheetTemplates', 'Collaborators': 'CollaboratorTemplates',
        'Source': 'TargetSystems', 'Target': 'TargetSystems',
    }
    assert payload['targetSystems-Expanded'][0]['value']['instanceId'] == ID
    assert payload['workflow']['revision'] == 'A'


def test_change_application_expands_only_its_configuration_collections(monkeypatch):
    entity = 'ChangeMgtApplications'
    root = {'InstanceID': ID, 'Name': 'Configuration'}
    fields = tuple(catalog.change.COLLECTIONS[entity].values())
    reads = AsyncMock(side_effect=[json.dumps(root), json.dumps({**root, **dict.fromkeys(fields, [])})])
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(catalog.get_catalog_item(entity, instance_id=ID, include_details=True))
    assert result['complete'] and all(result['data'][field] == [] for field in fields)
    assert reads.await_args.kwargs['params'] == {'$expand': ','.join(fields)}


def test_collaborator_template_prevents_setting_runtime_status():
    schemas = {'CollaboratorEntryChanges': {'required': ['collaborator', 'role', 'sheetLevel']}}
    schema = {'properties': {'collaboratorEntries': {
        'items': {'$ref': '#/components/schemas/CollaboratorEntryChanges'},
    }}}
    row = {'collaborator': {'name': 'Engineer'}, 'role': {'name': 'Reviewer'}, 'sheetLevel': 1, 'status': 1}
    catalog._validate_process_definition('CollaboratorTemplates', {'collaboratorEntries': [row]}, 'POST', schema, schemas)
    with pytest.raises(ValueError, match='待处理状态'):
        catalog._validate_process_definition(
            'CollaboratorTemplates', {'collaboratorEntries': [{**row, 'status': 2}]}, 'POST', schema, schemas,
        )


def test_quality_dictionary_uses_existing_reads_and_catalog_writes():
    def choices(annotation):
        return {option for arg in catalog.get_args(annotation) for option in catalog.get_args(arg)}

    dictionary = set(catalog.get_args(catalog.quality_modeling.Dictionary))
    assert dictionary <= choices(catalog.WritableCatalogEntity)
    assert dictionary.isdisjoint(choices(catalog.BrowsableEntity) | choices(catalog.DetailEntity))
    assert 'ProcessObjectTemplates' not in catalog.WRITABLE_CATALOG_ENTITIES
    assert 'ProcessObjectTemplates' in choices(catalog.DetailEntity)


def test_quality_failure_mode_group_rejects_nested_self_reference(monkeypatch):
    child = {'Name': 'Child', 'InstanceID': '00000000000000bb', 'Groups': [{'Name': 'Parent', 'InstanceID': ID}]}
    resolve = AsyncMock(return_value=child)
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    with pytest.raises(ValueError, match='循环'):
        asyncio.run(catalog._check_quality_dictionary_references(
            'FailureModeGroups', {'groups': [{'name': 'Child'}]}, {'Name': 'Parent', 'InstanceID': ID},
        ))
    assert resolve.await_args.args[0] == 'FailureModeGroups'


def test_quality_investigation_binds_failure_mode_severity_and_action(monkeypatch):
    resolve = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    payload = {'failures-Expanded': [{'listItemAction': 'add', 'value': {
        'failureMode': {'name': 'Mode'}, 'failureSeverity': {'name': 'Severity'}, 'failureType': {'name': 'Action'},
    }}]}
    asyncio.run(catalog._check_catalog_references('ActivityTemplateInvestigations', payload))
    assert [call.args[1] for call in resolve.await_args_list] == ['FailureModes', 'FailureSeverities', 'FailureActionTypes']
    assert payload['failures-Expanded'][0]['value']['failureSeverity']['instanceId'] == ID


def test_quality_stage_approval_definitions_use_existing_templates_and_reject_execution_fields(monkeypatch):
    resolve = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    schema = {'ApprovalSheetChanges': {'required': ['approvalDecisionList']},
              'ApprovalSheetEntryChanges': {'required': ['sheetLevel', 'editOption', 'substituteOption']}}
    entry = {'approver': {'name': 'Reviewer'}, 'approverRole': {'name': 'Quality'},
             'sheetLevel': 1, 'editOption': 1, 'substituteOption': 1}
    payload = {'approvalSheets': [{'approvalDecisionList': {'name': 'Decisions'},
                                  'approvalSheetTemplate': {'name': 'Template'}, 'approvalEntries': [entry]}]}
    catalog._validate_quality_definition(payload, 'POST', schema)
    asyncio.run(catalog._check_catalog_references('PhaseTemplates', payload))
    assert [call.args[1] for call in resolve.await_args_list] == [
        'ApprovalSheetTemplates', 'ApprovalDecisionLists', 'Employees', 'Roles',
    ]
    entry['firstRoutedOn'] = '2026-12-06T01:00:00Z'
    with pytest.raises(ValueError, match='定义字段'):
        catalog._validate_quality_definition(payload, 'POST', schema)


def approval_contract(entity, method):
    collection = next(iter(catalog.APPROVAL_COLLECTIONS[entity]))
    string = {'type': 'string'}
    number = {'type': 'integer'}
    boolean = {'type': 'boolean'}
    ref = {'type': 'object', 'properties': {'name': string, 'instanceId': string}}
    if entity == 'ApprovalSheetTemplates':
        row = {'approver': ref, 'approverRole': ref, 'sheetLevel': number, 'substituteOption': number,
               'editOption': number, 'firstRoutedOn': string}
        required = ['sheetLevel', 'substituteOption', 'editOption']
        root_required = ['name', 'approvalDecisionList']
    else:
        row = {'name': string, 'decisionType': number, 'includeComments': boolean}
        required = ['name']
        root_required = ['name', collection, collection + '-Expanded']
    row_ref = {'$ref': '#/components/schemas/Row'}
    schema = {'type': 'object', 'required': root_required, 'properties': {
        'name': string, 'approvalDecisionList': ref, collection: {'type': 'array', 'items': row_ref},
        collection + '-Expanded': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'key': ref, 'index': number, 'listItemAction': string, 'value': row_ref,
        }}},
    }}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    path = '/api/' + entity + ('/{key}' if method == 'PUT' else '')
    return method, path, op, {'Row': {'type': 'object', 'required': required, 'properties': row}}


def test_create_approval_decision_list_accepts_explicit_additions(monkeypatch):
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=approval_contract('ApprovalDecisionLists', 'POST')))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    fields = {'Name': 'Choices', 'ApprovalDecisions-Expanded': [
        {'ListItemAction': 'add', 'Value': {'Name': 'Accept', 'DecisionType': 10, 'IncludeComments': True}},
        {'ListItemAction': 'add', 'Value': {'Name': 'Decline', 'DecisionType': 20}},
    ]}
    run(catalog.create_catalog_item('ApprovalDecisionLists', fields))
    assert submit.await_args.args[:3] == ('ApprovalDecisionLists', 'POST', '/api/ApprovalDecisionLists')
    assert submit.await_args.args[3]['approvalDecisions-Expanded'][0]['value']['includeComments'] is True
    fields['ApprovalDecisions-Expanded'][1]['Value']['Name'] = 'accept'
    assert run(catalog.create_catalog_item('ApprovalDecisionLists', fields))['submission_state'] == 'not_submitted'
    assert submit.await_count == 1


def test_create_approval_template_binds_configured_list_and_actors(monkeypatch):
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=approval_contract('ApprovalSheetTemplates', 'POST')))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    resolve = AsyncMock(side_effect=lambda ctx, entity, ref: {**ref, 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    fields = {'Name': 'Review', 'ApprovalDecisionList': {'Name': 'Choices'}, 'ApprovalEntries': [{
        'Approver': {'Name': 'Reviewer'}, 'ApproverRole': {'Name': 'Quality'},
        'SheetLevel': 1, 'EditOption': 1, 'SubstituteOption': 1,
    }]}
    run(catalog.create_catalog_item('ApprovalSheetTemplates', fields))
    assert [call.args[1] for call in resolve.await_args_list] == ['ApprovalDecisionLists', 'Employees', 'Roles']
    sent = submit.await_args.args[3]
    assert sent['approvalDecisionList']['instanceId'] == sent['approvalEntries'][0]['approverRole']['instanceId'] == ID
    fields['ApprovalEntries'][0]['FirstRoutedOn'] = '2026-12-06T01:00:00Z'
    assert 'firstRoutedOn' in run(catalog.create_catalog_item('ApprovalSheetTemplates', fields))['error']
    assert submit.await_count == 1


def test_approval_decision_delta_targets_original_item_and_reads_back(monkeypatch):
    entity = 'ApprovalDecisionLists'
    entry_id = '00000000000000bb'
    base = {'InstanceID': ID, 'Name': 'Choices'}
    old = {'InstanceID': entry_id, 'Name': 'Accept', 'IncludeComments': False}
    expanded = {**base, 'ApprovalDecisions': [old]}
    updated = {**base, 'ApprovalDecisions': [{**old, 'IncludeComments': True}]}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=approval_contract(entity, 'PUT')))
    writes = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    reads = AsyncMock(side_effect=[json.dumps(row) for row in (base, expanded, base, updated)])
    monkeypatch.setattr(catalog, 'request', writes)
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(catalog.update_catalog_item(entity, ID, 'Choices', {'ApprovalDecisions-Expanded': [{
        'key': {'instanceId': entry_id}, 'listItemAction': 'change', 'value': {'includeComments': True},
    }]}))
    assert result['submission_state'] == 'acknowledged'
    assert result['field_checks'] == {'ApprovalDecisions': True}
    assert writes.await_count == 1
    assert reads.await_args.kwargs['params'] == {'$expand': 'ApprovalDecisions'}


def test_business_rule_definition_resolves_handler_and_reads_expanded_data(monkeypatch):
    ref = {'type': 'object', 'properties': {'name': {'type': 'string'}, 'instanceId': {'type': 'string'}}}
    data = {'type': 'object', 'required': ['scope', 'contextType'], 'properties': {
        'scope': {'type': 'integer'}, 'contextType': {'type': 'integer'},
        'handlers': {'type': 'array', 'items': ref},
    }}
    schema = {'type': 'object', 'properties': {'data': {'$ref': '#/components/schemas/RuleData'}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    path = f'/api/BusinessRules/{ID}'
    handler_id = '00000000000000bc'
    target = {'InstanceID': ID, 'Name': 'Rule'}
    handler = {'InstanceID': handler_id, 'Name': 'Check'}
    stored = {**target, 'Data': {'Scope': 1, 'ContextType': 2, 'Handlers': [handler], 'Parameters': []}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(
        return_value=('PUT', '/api/BusinessRules/{key}', op, {'RuleData': data})))
    writes = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    reads = AsyncMock(side_effect=lambda method, route, **kw: json.dumps(
        {'value': [handler]} if route == '/api/BusinessRuleHandlers' else
        handler if route == f'/api/BusinessRuleHandlers/{handler_id}' else
        stored if (kw.get('params') or {}).get('$expand') else target))
    monkeypatch.setattr(catalog, 'request', writes)
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(catalog.update_catalog_item('BusinessRules', ID, 'Rule', {
        'Data': {'Scope': 1, 'ContextType': 2, 'Handlers': [{'Name': 'Check'}]},
    }))
    assert writes.await_args.args == ('PUT', path)
    assert writes.await_args.kwargs['body']['data']['handlers'] == [{'name': 'Check', 'instanceId': handler_id}]
    assert result['submission_state'] == 'acknowledged' and result['field_checks'] == {'Data': True}
    assert reads.await_args.kwargs['params']['$expand'] == 'Data($expand=Parameters)'


@pytest.mark.parametrize(('entity', 'step_type', 'spec_entity'), [
    ('BusinessProcessWorkflows', '#modeling.BusinessProcessSpecStepChanges', 'BusinessProcessSpecs'),
    ('ChangeMgtWorkflows', '#modeling.ChangeMgtSpecStepChanges', 'ChangeMgtSpecs'),
])
def test_workflow_configuration_uses_its_own_typed_steps(monkeypatch, entity, step_type, spec_entity):
    ref = lambda name: {'$ref': f'#/components/schemas/{name}'}
    schema = {'type': 'object', 'properties': {'steps': {'type': 'array', 'items': ref('StepChanges')}}}
    schemas = {
        'StepChanges': {'type': 'object', 'required': ['name'], 'properties': {'name': {'type': 'string'}}},
        'BaseObjectRef': {'type': 'object', 'properties': {'instanceId': {'type': 'string'}}},
        'RevisionedObjectRef': {'type': 'object', 'properties': {
            'name': {'type': 'string'}, 'revision': {'type': 'string'},
        }},
    }
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    contract = ('POST', '/api/' + entity, op, schemas)
    fields = {'Steps': [{
        '@odata.type': step_type, 'Name': 'Approve',
        'Spec': {'Name': 'Approval', 'Revision': 'A'},
    }]}
    payload = catalog._body(entity, fields, contract, require_fields=True)
    assert payload['steps'][0]['spec'] == {'name': 'Approval', 'revision': 'A'}
    resolve = AsyncMock(return_value={'name': 'Approval', 'revision': 'A', 'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    asyncio.run(catalog._check_catalog_references(entity, payload))
    assert resolve.await_args.args[1:] == (spec_entity, {'name': 'Approval', 'revision': 'A'})
    fields['Steps'][0]['@odata.type'] = '#modeling.UnknownStepChanges'
    with pytest.raises(ValueError, match='OData'):
        catalog._body(entity, fields, contract, require_fields=True)


def test_business_process_details_use_collection_identity_and_expansion(monkeypatch):
    entity = 'BusinessProcessSpecs'
    record = {'InstanceID': ID, 'Name': "Order's flow", 'Revision': 'A', 'BPSpecBizRuleTxnMap': []}
    reads = AsyncMock(return_value=json.dumps({'value': [record]}))
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(catalog.get_catalog_item(entity, name=record['Name'], revision='A', include_details=True))
    assert result['complete'] and result['data'] == record
    lookup, details = reads.await_args_list
    assert lookup.args == details.args == ('GET', '/api/BusinessProcessSpecs')
    assert lookup.kwargs['params']['$filter'] == "Name eq 'Order''s flow' and Revision eq 'A'"
    assert details.kwargs['params']['$filter'] == f"InstanceID eq '{ID}'"
    assert details.kwargs['params']['$expand'] == 'BPSpecBizRuleTxnMap'
    reads.return_value = json.dumps({'value': [{**record, 'InstanceID': '00000000000000ff'}]})
    assert run(catalog.get_catalog_item(entity, instance_id=ID))['submission_state'] == 'not_submitted'


def test_standard_bom_list_and_native_contract(monkeypatch):
    reads = AsyncMock(return_value='{"value":[]}')
    monkeypatch.setattr(process_context, 'request', reads)
    assert run(catalog.list_catalog_items('BOMs', "B'1", 'R2'))['complete']
    assert reads.call_args.args == ('GET', '/api/BOMs')
    assert reads.call_args.kwargs['params']['$filter'] == "Name eq 'B''1' and Revision eq 'R2'"
    contract = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog.native, 'get_contract', contract)
    run(catalog.get_catalog_contract('ERPBOMs', 'advanced_event', maintenance=True))
    service = contract.await_args.args[0]
    assert (service.name, service.entity, service.revisioned) == ('ERPBOMMaint', 'ERPBOMs', True)


def test_product_revision_requires_exact_ror_and_no_existing_target(monkeypatch):
    contract = AsyncMock(return_value=(
        'PATCH', '/api/Products', {'requestBody': {'content': {'application/json': {'schema': {
            'type': 'object', 'required': ['name', 'revision', 'productType'], 'properties': {
                'name': {'type': 'string'}, 'revision': {'type': 'string'}, 'isRevOfRcd': {'type': 'boolean'},
                'productType': {'type': 'object', 'properties': {'name': {'type': 'string'}}},
            },
        }}}}}, {},
    ))
    monkeypatch.setattr(catalog, '_contract', contract)
    base = {'Name': 'P', 'Revision': 'A', 'InstanceID': ID, 'IsRevOfRcd': True}
    reads = AsyncMock(side_effect=[json.dumps(base), '{"value":[]}', '{"value":[]}'])
    monkeypatch.setattr(process_context, 'request', reads)
    http = AsyncMock(return_value='{"value":"Applied"}')
    monkeypatch.setattr(catalog, 'request', http)
    result = run(catalog.revise_catalog_item('Products', 'create_revision', 'P', 'B', ID, 'A',
                                             {'productType': {'Name': 'Known'}}))
    assert result['route'] == '/api/Products'
    assert http.call_args.args == ('PATCH', '/api/Products')
    assert http.call_args.kwargs['body'] == {
        'name': 'P', 'revision': 'B', 'isRevOfRcd': False, 'productType': {'name': 'Known'},
    }
    assert reads.call_args_list[1].kwargs['params']['$filter'] == "Name eq 'P' and Revision eq 'B'"
    http.reset_mock()
    reads.side_effect = [json.dumps({**base, 'IsRevOfRcd': False})]
    result = run(catalog.revise_catalog_item('Products', 'create_revision', 'P', 'B', ID, 'A',
                                             {'productType': {'name': 'Known'}}))
    assert result['submission_state'] == 'not_submitted'
    http.assert_not_awaited()


def test_existing_primary_writes_are_not_reintroduced(monkeypatch):
    update = AsyncMock()
    monkeypatch.setattr(catalog.native, 'update', update)
    assert run(catalog.update_catalog_maintenance('Products', ID, 'P', {
        'objectChanges': {'BOM': None},
    }, 'A'))['submission_state'] == 'not_submitted'
    assert run(catalog.update_catalog_maintenance('BOMs', ID, 'B', {
        'objectChanges': {'materialList': []},
    }, '1'))['submission_state'] == 'not_submitted'
    assert run(catalog.request_catalog_selection_values('Products'))['submission_state'] == 'not_submitted'
    update.assert_not_awaited()


@pytest.mark.parametrize('entity,collection', [('MasterRecipes', 'eProcedureDetails'),
                                               ('RecipeLists', 'tasks'), ('TrainingRequirements', 'trainers')])
def test_catalog_create_accepts_one_required_collection_form(monkeypatch, entity, collection):
    schema = {'type': 'object', 'required': ['name', 'revision', collection, collection+'-Expanded'],
              'properties': {'name': {'type': 'string'}, 'revision': {'type': 'string'},
                             **{key: {'type': 'array', 'items': {'type': 'string'}}
                                for key in (collection, collection+'-Expanded')}}}
    path = f'/api/{entity}'
    monkeypatch.setattr(catalog.native, 'read_operation_contract', AsyncMock(return_value=(
        {'requestBody': {'content': {'application/json': {'schema': schema}}}}, {},
    )))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    fields = {'name': 'Demo', 'revision': 'A', collection: []}
    run(catalog.create_catalog_item(entity, fields))
    assert submit.await_args.args == (entity, 'POST', path, fields)
    assert run(catalog.create_catalog_item(entity, {**fields, collection+'-Expanded': []}))['submission_state'] == 'not_submitted'
    submit.assert_awaited_once()


def test_training_record_lookup_binds_employee_and_requirement(monkeypatch):
    from tools import production_reporting as production
    requirement_id = 'd' * 16
    resolve = AsyncMock(side_effect=[{'InstanceID': ID}, {'InstanceID': requirement_id, 'Revision': 'A'}])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    query = AsyncMock(return_value=[{'EmployeeId': ID, 'TrainingRequirementId': requirement_id}])
    monkeypatch.setattr(production, 'query_rows', query)
    result = run(catalog.get_employee_training_records('Operator', 'Training', 'A'))
    assert result['rows'] and result['training_requirement_revision'] == 'A'
    assert f"EmployeeId='{ID}' AND TrainingRequirementId='{requirement_id}'" in query.await_args.args[0]


@pytest.mark.parametrize(('procedure', 'expected_task'), [('ElectronicProcedures', 'TaskLists'),
                                                       ('MfgOrderProcedures', 'MfgOrderTaskLists')])
def test_procedure_binds_to_fixed_version_in_correct_task_catalog(monkeypatch, procedure, expected_task):
    resolve = AsyncMock(return_value={'Name': 'Inspect', 'Revision': 'A', 'InstanceID': ID})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    fields = {'eProcedureDetails': [{'sequence': 1, 'taskList': {'name': 'Inspect', 'revision': 'A'}}]}
    asyncio.run(catalog._check_procedure_task_lists(procedure, fields))
    assert resolve.await_args.args == (expected_task, {'Name': 'Inspect', 'Revision': 'A'})
    assert fields['eProcedureDetails'][0]['taskList'] == {
        'name': 'Inspect', 'revision': 'A', 'instanceId': ID, 'useROR': False,
    }
    fields['eProcedureDetails'][0]['taskList']['useROR'] = True
    with pytest.raises(ValueError, match='固定版本'):
        asyncio.run(catalog._check_procedure_task_lists(procedure, fields))
    resolve.assert_awaited_once()


def test_instruction_details_expands_original_instance_and_marks_pagination(monkeypatch):
    base = {'Name': 'Inspect', 'Revision': 'A', 'InstanceID': ID}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps({**base, 'Tasks': [{'Name': 'Count'}],
                                                              'Tasks@odata.nextLink': '/next'})])
    monkeypatch.setattr(process_context, 'request', read)
    result = run(catalog.get_catalog_item('MfgOrderTaskLists', instance_id=ID, include_details=True))
    assert result['data']['Tasks'] == [{'Name': 'Count'}] and not result['complete']
    assert read.await_args.args == ('GET', '/api/MfgOrderTaskLists/'+ID)
    assert read.await_args.kwargs['params'] == {'$expand': 'Tasks'}


@pytest.mark.parametrize(('entity', 'collection'), [
    ('TaskLists', 'VariantTasks'), ('DateReqs', 'Checklist'), ('CarrierStatusCodes', 'StatusReasons'),
    ('ScaleStatusCodes', 'StatusReasons'),
    ('PrinterLabelDefinitions', 'LabelTags'), ('ERPRoutes', 'RouteSteps'),
    ('ResponseSets', 'Responses'), ('Customers', 'CustomerContacts'),
])
def test_detail_selection_for_all_stages(monkeypatch, entity, collection):
    base = {'Name': 'Sample', 'InstanceID': ID, 'Revision': 'A'}
    read = AsyncMock(side_effect=[
        json.dumps({'value': [base]}), json.dumps(base), json.dumps({**base, collection: []}),
    ])
    monkeypatch.setattr(process_context, 'request', read)
    revision = 'A' if entity in catalog.REVISIONED else None
    result = run(catalog.get_catalog_item(entity, name='Sample', revision=revision, detail_fields=[collection]))
    assert result['complete'] and result['data'][collection] == []
    expected = ({'$select': 'InstanceID,Name,StatusReasons'} if entity in ('CarrierStatusCodes', 'ScaleStatusCodes')
                else {'$expand': collection})
    assert read.await_args.kwargs['params'] == expected
    result = run(catalog.get_catalog_item(entity, instance_id=ID, detail_fields=['Unlisted']))
    assert result['submission_state'] == 'not_submitted'
    assert read.await_count == 3


def test_delta_update_reads_back_expanded_collection(monkeypatch):
    fields = {'customerContacts-Expanded': [{'listItemAction': 'add', 'value': {'name': 'Contact'}}]}
    operation = {'requestBody': {'content': {'application/json': {'schema': {
        'type': 'object', 'properties': {'customerContacts-Expanded': {
            'type': 'array', 'items': {'type': 'object', 'properties': {
                'listItemAction': {'type': 'string'},
                'value': {'type': 'object', 'properties': {'name': {'type': 'string'}}},
            }},
        }},
    }}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/Customers/{key}', operation, {})))
    base = {'InstanceID': ID, 'Name': 'Sample'}
    read = AsyncMock(side_effect=[
        json.dumps(base), json.dumps(base), json.dumps({**base, 'CustomerContacts': []}),
    ])
    monkeypatch.setattr(process_context, 'request', read)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, 'request', submit)
    result = run(catalog.update_catalog_item('Customers', ID, 'Sample', fields))
    assert submit.await_args.kwargs['body'] == fields
    assert result['readback_details_complete'] and result['readback']['CustomerContacts'] == []


def test_sales_order_resolves_product_unit_and_container_identity(monkeypatch):
    product_id = '00000000000000a1'
    container_id = '00000000000000a2'
    resolve = AsyncMock(side_effect=[{'Name': 'P', 'InstanceID': product_id, 'Revision': 'A'},
                                     {'Name': 'EA', 'InstanceID': ID}])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    status = AsyncMock(return_value=({}, container_id))
    monkeypatch.setattr(catalog, 'container_state', status)
    fields = {'product': {'name': 'P', 'revision': 'A'}, 'uom': {'name': 'EA'}, 'qty': 5,
              'containers-Expanded': [{'listItemAction': 'add', 'value': {'name': 'Box'}}]}
    asyncio.run(catalog._check_catalog_references('SalesOrders', fields))
    assert [call.args[0] for call in resolve.await_args_list] == ['Products', 'UOMs']
    assert fields['product']['instanceId'] == product_id
    assert fields['containers-Expanded'][0]['value'] == {'name': 'Box', 'instanceId': container_id}
    status.assert_awaited_once_with('Box', None)


def test_shipment_location_resolves_within_factory_and_checks_parent(monkeypatch):
    factory = {'InstanceID': ID, 'Name': 'North Plant'}
    location_id = '00000000000000f1'
    resolve = AsyncMock(return_value=factory)
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    get = AsyncMock(return_value={**factory, 'Locations': [{'Name': 'Bay 2', 'InstanceID': location_id}]})
    monkeypatch.setattr(process_context.ReadContext, 'get', get)
    ctx = process_context.ReadContext()
    assert asyncio.run(catalog._resolve_shipment_location(ctx, {'name': 'Bay 2'}, {'instanceId': ID})) == {
        'name': 'Bay 2', 'instanceId': location_id, 'parent': {'instanceId': ID},
    }
    get.assert_awaited_once_with('Factories', ID, {'$expand': 'Locations'})
    with pytest.raises(ValueError, match='父工厂'):
        asyncio.run(catalog._resolve_shipment_location(
            ctx, {'name': 'Bay 2', 'parent': {'instanceId': '00000000000000f2'}}, {'instanceId': ID},
        ))


def test_customer_primary_contact_can_be_transferred_in_one_update(monkeypatch):
    target = {'InstanceID': ID, 'Name': 'Customer'}
    original = {**target, 'CustomerContacts': [{'Name': 'Old', 'PrimaryContact': True}]}
    monkeypatch.setattr(catalog, '_expand_catalog_details', AsyncMock(return_value=original))
    add = {'listItemAction': 'add', 'value': {'name': 'New', 'primaryContact': True}}
    ctx = process_context.ReadContext()
    with pytest.raises(ValueError, match='已有主要联系人'):
        asyncio.run(catalog._check_customer_primary_contact(ctx, target, [add]))
    asyncio.run(catalog._check_customer_primary_contact(ctx, target, [
        {'listItemAction': 'change', 'key': {'name': 'Old'}, 'value': {'primaryContact': False}}, add,
    ]))


def test_file_print_queue_requires_output_path_and_valid_encoding():
    with pytest.raises(ValueError, match='文件输出路径'):
        asyncio.run(catalog._check_catalog_references('PrintQueues', {'outputToFile': True}))
    asyncio.run(catalog._check_catalog_references(
        'PrintQueues', {'outputToFile': True}, {'PrintFile': r'C:\\Labels\\order.txt'},
    ))
    with pytest.raises(ValueError, match='encodingType'):
        catalog._validate_order_shipping_fields('PrintQueues', {'encodingType': 9})


def test_spec_and_order_bind_their_own_procedure_catalog(monkeypatch):
    from tools import mfgorders, specs

    resolve = AsyncMock(return_value={'Name': 'Inspect', 'Revision': 'A', 'InstanceID': ID})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    spec_submit = AsyncMock(return_value='{}')
    order_submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(specs, 'request', spec_submit)
    monkeypatch.setattr(mfgorders, 'request', order_submit)
    ref = {'name': 'Inspect', 'revision': 'A'}
    run(specs.update_spec(ID, electronic_procedure=ref))
    run(mfgorders.update_mfgorder(ID, pre_production_procedure=ref, post_production_procedure=ref))
    expected = {**ref, 'instanceId': ID, 'useROR': False}
    assert spec_submit.await_args.kwargs['body'] == {'electronicProcedure': expected}
    assert order_submit.await_args.kwargs['body'] == {
        'preProductionProcedure': expected, 'postProductionProcedure': expected,
    }
    assert [call.args[0] for call in resolve.await_args_list] == [
        'ElectronicProcedures', 'MfgOrderProcedures', 'MfgOrderProcedures',
    ]
    result = asyncio.run(specs.update_spec(ID, electronic_procedure={'name': 'Inspect'}))
    assert 'revision' in result
    spec_submit.assert_awaited_once()


@pytest.mark.parametrize(('entity', 'revisioned'), [
    ('ElectronicProcedures', True), ('DateReqs', True), ('ToolPlans', False), ('PrinterLabelDefinitions', True),
    ('ERPRoutes', True), ('ChecklistTemplates', True), ('Customers', False),
])
def test_seven_stage_entities_use_existing_catalog_routes(entity, revisioned):
    assert catalog._route(entity, 'create') == ('POST', '/api/' + entity)
    assert catalog._route(entity, 'update') == ('PUT', '/api/' + entity + '/{key}')
    assert catalog._native_service(entity).revisioned == revisioned
    assert entity in catalog.WRITABLE_CATALOG_ENTITIES


@pytest.mark.parametrize(('entity', 'recipient', 'collection', 'row'), [
    ('ElectronicProcedures', 'TaskLists', 'eProcedureDetails',
     {'sequence': 1, 'taskList': {'name': 'Preflight', 'revision': 'A'}}),
    ('MfgOrderProcedures', 'MfgOrderTaskLists', 'eProcedureDetails',
     {'sequence': 1, 'taskList': {'name': 'Preflight', 'revision': 'A'}}),
    ('TaskLists', 'TaskLists', 'tasks', {'name': 'Check', 'sequence': 1, 'taskType': 1, 'minIterations': 1}),
    ('MfgOrderTaskLists', 'MfgOrderTaskLists', 'tasks',
     {'name': 'Check', 'sequence': 1, 'taskType': 1, 'minIterations': 1}),
])
def test_work_instruction_create_validates_details_and_targets_correct_catalog(monkeypatch, entity, recipient,
                                                                              collection, row):
    string = {'type': 'string'}
    integer = {'type': 'integer'}
    row_fields = {'sequence': integer, 'name': string, 'minIterations': integer, 'taskType': integer,
                  'taskList': {'type': 'object', 'properties': {'name': string, 'revision': string}}}
    ref = {'$ref': '#/components/schemas/Detail'}
    delta = collection + '-Expanded'
    required = ['sequence', 'taskList'] if collection == 'eProcedureDetails' else [
        'name', 'sequence', 'taskType', 'minIterations',
    ]
    schema = {'type': 'object', 'required': ['name', 'revision', 'executionMode', collection, delta], 'properties': {
        'name': string, 'revision': string, 'executionMode': integer, collection: {'type': 'array', 'items': ref},
        delta: {'type': 'array', 'items': {'type': 'object', 'properties': {'value': ref, 'listItemAction': string}}},
        'prerequisiteTaskList': row_fields['taskList'],
    }}
    schemas = {'Detail': {'type': 'object', 'required': required, 'properties': row_fields}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('POST', '/api/' + entity, op, schemas)))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    resolve = AsyncMock(return_value={'Name': 'Preflight', 'Revision': 'A', 'InstanceID': ID})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    fields = {'name': 'Sample', 'revision': 'A', 'executionMode': 1, delta: [{'listItemAction': 'add', 'value': row}]}
    if collection == 'tasks':
        fields['prerequisiteTaskList'] = {'name': 'Preflight', 'revision': 'A'}
    run(catalog.create_catalog_item(entity, fields))
    assert submit.await_args.args[:3] == (entity, 'POST', '/api/' + entity)
    ref = {'name': 'Preflight', 'revision': 'A', 'instanceId': ID, 'useROR': False}
    body = submit.await_args.args[3]
    assert (body['prerequisiteTaskList'] if collection == 'tasks' else body[delta][0]['value']['taskList']) == ref
    assert resolve.await_args.args[0] == recipient
    result = run(catalog.create_catalog_item(entity, {**fields, delta: [
        {'listItemAction': 'add', 'value': {'sequence': 1}},
    ]}))
    assert result['submission_state'] == 'not_submitted'
    submit.assert_awaited_once()


def test_task_list_prevents_direct_self_reference(monkeypatch):
    resolve = AsyncMock(return_value={'Name': 'Check', 'Revision': 'A', 'InstanceID': ID})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    with pytest.raises(ValueError, match='自身'):
        asyncio.run(catalog._check_procedure_task_lists('TaskLists', {
            'prerequisiteTaskList': {'name': 'Check', 'revision': 'A'},
        }, {'Name': 'Check', 'Revision': 'A', 'InstanceID': ID}))


def test_procedure_write_timeout_is_unknown_without_second_submission(monkeypatch):
    write = AsyncMock(return_value='❌ Request timed out')
    monkeypatch.setattr(catalog, 'request', write)
    result = run(catalog._submit('ElectronicProcedures', 'PUT', f'/api/ElectronicProcedures/{ID}', {}, instance_id=ID))
    assert result['submission_state'] == 'unknown' and result['readback_required']
    write.assert_awaited_once()


@pytest.mark.parametrize('entity', ['SchedulingRoutes', 'ERPRoutes'])
def test_routing_update_preserves_route_step_sequence_and_binds_product(monkeypatch, entity):
    string = {'type': 'string'}
    reference = {'type': 'object', 'properties': {'name': string, 'revision': string}}
    line = {'type': 'object', 'required': ['name'], 'properties': {'name': string, 'sequence': string}}
    schema = {'type': 'object', 'properties': {
        'product': reference, 'routeSteps': {'type': 'array', 'items': {'$ref': '#/components/schemas/Step'}},
        'routeSteps-Expanded': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'listItemAction': string, 'value': {'$ref': '#/components/schemas/Step'},
        }}},
    }}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract',
                        AsyncMock(return_value=('PUT', f'/api/{entity}/{{key}}', op, {'Step': line})))
    target = {'Name': 'Route', 'Revision': 'A', 'InstanceID': ID}
    product_id = '1234567890abcdef'
    resolve = AsyncMock(side_effect=[target, {'Name': 'Product', 'Revision': 'B', 'InstanceID': product_id}])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    changes = [{'listItemAction': 'add', 'value': {'name': 'Assembly', 'sequence': '0010'}}]
    fields = {'product': {'name': 'Product', 'revision': 'B'}, 'routeSteps-Expanded': changes}
    run(catalog.update_catalog_item(entity, ID, 'Route', fields, 'A'))
    assert resolve.await_args.args == ('Products', {'Name': 'Product', 'Revision': 'B'})
    assert submit.await_args.args[2] == f'/api/{entity}/{ID}'
    body = submit.await_args.args[3]
    assert body['routeSteps-Expanded'] == changes
    assert body['product'] == {'name': 'Product', 'revision': 'B', 'instanceId': product_id, 'useROR': False}
    error = run(catalog.update_catalog_item(entity, ID, 'Route', {**fields, 'routeSteps-Expanded': [
        {'listItemAction': 'add', 'value': {'sequence': '0020'}},
    ]}, 'A'))
    assert error['submission_state'] == 'not_submitted'
    submit.assert_awaited_once()


def test_bill_of_process_resolves_spec_and_preserves_explicit_ror(monkeypatch):
    resolve = AsyncMock(side_effect=[
        {'Name': 'Fabricate', 'Revision': 'A', 'InstanceID': ID},
        {'Name': 'Guide', 'Revision': 'B', 'InstanceID': '1234567890abcdef'},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    row = {'name': 'Override', 'spec': {'name': 'Fabricate', 'revision': 'A'},
           'electronicProcedure': {'name': 'Guide', 'useROR': True}}
    asyncio.run(catalog._check_catalog_references('BillOfProcesses', {'billOfProcessOverrides': [row]}))
    assert row['spec'] == {'name': 'Fabricate', 'revision': 'A', 'instanceId': ID, 'useROR': False}
    assert row['electronicProcedure'] == {'name': 'Guide', 'useROR': True}
    assert [call.args[0] for call in resolve.await_args_list] == ['Specs', 'ElectronicProcedures']


def test_production_process_preserves_native_list_failure_and_does_not_submit(monkeypatch):
    string = {'type': 'string'}
    schema = {'type': 'object', 'required': ['name', 'revision', 'executionMode', 'eProcedureDetails'],
              'properties': {'name': string, 'revision': string, 'executionMode': {'type': 'integer'},
                             'eProcedureDetails': {'type': 'array', 'items': {'type': 'object'}}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('POST', '/api/ProductionProcesses', op, {})))
    read = AsyncMock(return_value='❌ HTTP 400 Error\nNon-persistent field Name of CDO ProductionProcessBase')
    monkeypatch.setattr(process_context, 'request', read)
    submit = AsyncMock()
    monkeypatch.setattr(catalog, '_submit', submit)
    listed = run(catalog.list_catalog_items('ProductionProcesses'))
    assert listed['complete'] is False and 'rows' not in listed
    result = run(catalog.create_catalog_item('ProductionProcesses', {
        'name': 'Process', 'revision': 'A', 'executionMode': 1, 'eProcedureDetails': [],
    }))
    assert result['submission_state'] == 'not_submitted' and 'ProductionProcessBase' in result['error']
    submit.assert_not_awaited()


def test_date_maintenance_validates_checklist_and_notification_references(monkeypatch):
    string = {'type': 'string'}
    ref = {'type': 'object', 'properties': {'name': string, 'revision': string}}
    checklist = {'type': 'object', 'required': ['checklistId', 'instruction'], 'properties': {
        'checklistId': string, 'instruction': string, 'dataCollectionDef': ref, 'txnDate': string,
    }}
    schema = {'type': 'object', 'required': ['name', 'revision', 'maintenanceReason', 'scheduleDate'], 'properties': {
        'name': string, 'revision': string, 'maintenanceReason': ref, 'scheduleDate': string, 'bom': ref,
        'checklist': {'type': 'array', 'items': {'$ref': '#/components/schemas/Checklist'}},
        'dueEmailTarget-Expanded': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'listItemAction': string, 'value': ref,
        }}},
    }}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=(
        'POST', '/api/DateReqs', op, {'Checklist': checklist},
    )))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    resolve = AsyncMock(side_effect=[
        {'Name': 'PM', 'InstanceID': ID},
        {'Name': 'Parts', 'Revision': 'A', 'InstanceID': ID},
        {'Name': 'Measure', 'Revision': 'A', 'InstanceID': ID},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    typed_lookup = AsyncMock(return_value={'Name': 'Notify', 'InstanceID': ID})
    monkeypatch.setattr(catalog, '_read_typed_catalog_record', typed_lookup)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    checks = [{'checklistId': 'Check1', 'instruction': 'Verify condition',
               'dataCollectionDef': {'name': 'Measure', 'revision': 'A'}}]
    fields = {'name': 'Daily', 'revision': 'A', 'maintenanceReason': {'name': 'PM'},
              'scheduleDate': '2026-12-06T08:00:00+08:00', 'checklist': checks,
              'bom': {'name': 'Parts', 'revision': 'A'},
              'dueEmailTarget-Expanded': [{'listItemAction': 'add', 'value': {'name': 'Notify'}}]}
    run(catalog.create_catalog_item('DateReqs', fields))
    body = submit.await_args.args[3]
    assert [call.args[0] for call in resolve.await_args_list] == [
        'MaintenanceReasons', 'ResourceBOMs', 'DataCollectionDefs',
    ]
    assert typed_lookup.await_args.args[1:] == ('EMailNotifications', {'Name': 'Notify'})
    assert body['checklist'][0]['dataCollectionDef']['revision'] == 'A'
    assert body['dueEmailTarget-Expanded'][0]['value']['instanceId'] == ID
    assert run(catalog.create_catalog_item('DateReqs', {
        **fields, 'scheduleDate': '2026-12-06T08:00:00',
    }))['submission_state'] == 'not_submitted'
    assert 'CompleteMaintenance' in run(catalog.create_catalog_item('DateReqs', {
        **fields, 'checklist': [{**checks[0], 'txnDate': fields['scheduleDate']}],
    }))['error']
    submit.assert_awaited_once()


def test_recurring_maintenance_partial_update_checks_existing_seed_date():
    with pytest.raises(ValueError, match='结束日期'):
        asyncio.run(catalog._check_catalog_references('RecurringDateReqs',
            {'endDate': '2026-12-06T07:00:00+08:00'}, {'SeedDate': '2026-12-06T00:00:00Z'}))


def test_date_requirement_compares_schedule_instant_on_readback(monkeypatch):
    read = AsyncMock(return_value={'InstanceID': ID, 'Name': 'Daily', 'Revision': 'A',
                                  'ScheduleDate': '2026-12-06T00:00:00Z'})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', read)
    write = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    monkeypatch.setattr(catalog, 'request', write)
    result = run(catalog._submit('DateReqs', 'PUT', '/api/DateReqs/' + ID,
                                 {'scheduleDate': '2026-12-06T08:00:00+08:00'}, instance_id=ID))
    assert result['submission_state'] == 'acknowledged' and result['field_checks'] == {'ScheduleDate': True}
    write.assert_awaited_once()


def test_equipment_group_prevents_indirect_cycle(monkeypatch):
    nested_id = '00000000000000ac'
    resolve = AsyncMock(return_value={
        'Name': 'Nested', 'InstanceID': nested_id, 'Groups': [{'InstanceId': ID, 'Name': 'Parent'}],
    })
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    with pytest.raises(ValueError, match='循环层级'):
        asyncio.run(catalog._check_catalog_references('ToolGroups', {
            'groups-Expanded': [{'listItemAction': 'add', 'value': {'name': 'Nested', 'instanceId': nested_id}}],
        }, {'Name': 'Parent', 'InstanceID': ID}))
    resolve.assert_awaited_once_with('ToolGroups', {'Name': 'Nested', 'InstanceID': nested_id}, revisioned=False)


def test_carrier_status_detail_reads_structural_reason_codes(monkeypatch):
    base = {'Name': 'Available', 'InstanceID': ID, 'Availability': 1}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps({
        'Name': 'Available', 'InstanceID': ID, 'StatusReasons': [{'Name': 'Again'}],
    })])
    monkeypatch.setattr(process_context, 'request', read)
    result = run(catalog.get_catalog_item('CarrierStatusCodes', instance_id=ID, include_details=True))
    assert result['complete'] and result['data']['Availability'] == 1
    assert result['data']['StatusReasons'] == [{'Name': 'Again'}]
    assert read.await_args.kwargs['params'] == {'$select': 'InstanceID,Name,StatusReasons'}


def test_scale_partial_range_and_typed_references(monkeypatch):
    with pytest.raises(ValueError, match='工作范围'):
        asyncio.run(catalog._check_catalog_references('Scales', {'workingRangeMin': 6}, {
            'Name': 'Scale', 'InstanceID': ID, 'WorkingRangeMax': 5,
        }))
    resolve = AsyncMock(side_effect=[{'Name': 'Family', 'InstanceID': ID}, {'Name': 'kg', 'InstanceID': ID}])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    fields = {'resourceFamily': {'name': 'Family'}, 'uom': {'name': 'kg'}, 'workingRangeMin': 0, 'workingRangeMax': 5}
    asyncio.run(catalog._check_catalog_references('Scales', fields))
    assert [call.args[0] for call in resolve.await_args_list] == ['ScaleFamilies', 'UOMs']
    assert fields['uom']['instanceId'] == ID


def test_tool_plan_checks_limits_and_resolves_tool_requirements(monkeypatch):
    with pytest.raises(ValueError, match='最少需求'):
        catalog._validate_equipment_fields('ToolPlans', {'details': [{'minRequired': 3, 'maxRequired': 2}]})
    resolve = AsyncMock(side_effect=[{'Name': 'Family', 'InstanceID': ID}, {'Name': 'Group', 'InstanceID': ID}])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    row = {'itemName': 'Fit', 'toolFamily': {'name': 'Family'}, 'toolGroup': {'name': 'Group'},
           'minRequired': 1, 'maxRequired': 2}
    asyncio.run(catalog._check_catalog_references('ToolPlans', {'details': [row]}))
    assert [call.args[0] for call in resolve.await_args_list] == ['ToolFamilies', 'ToolGroups']
    assert row['toolFamily']['instanceId'] == row['toolGroup']['instanceId'] == ID


def test_quality_flow_accepts_edm_activity_rules_and_checks_scope(monkeypatch):
    text = {'type': 'string'}
    number = {'type': 'integer'}
    ref = {'$ref': '#/components/schemas/ProcessObjectChanges'}
    schema = {'type': 'object', 'required': ['name', 'revision'], 'properties': {
        'name': text, 'revision': text, 'details': {'type': 'array', 'items': ref},
    }}
    schemas = {
        'ProcessObjectChanges': {'type': 'object', 'required': ['name'], 'properties': {'name': text}},
        'BusinessRuleDataChanges': {'type': 'object', 'required': ['contextType', 'scope'], 'properties': {
            'contextType': number, 'scope': number, 'businessRuleToLoad': {
                'type': 'object', 'properties': {'name': text},
            },
        }},
    }
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract',
                        AsyncMock(return_value=('POST', '/api/ProcessModelTemplates', op, schemas)))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    resolved = AsyncMock(return_value={'Name': 'Inspect', 'InstanceID': ID})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolved)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit', submit)
    rule = {'scope': 1, 'contextType': 2, 'businessRuleToLoad': {'name': 'Inspect'}}
    activity = {'name': 'Step', '@odata.type': '#modeling.ActivityChanges', 'onExecuteRules': [rule]}
    fields = {'name': 'Flow', 'revision': 'A', 'details': [activity]}
    run(catalog.create_catalog_item('ProcessModelTemplates', fields))
    assert resolved.await_args.args == ('BusinessRules', {'Name': 'Inspect'})
    body = submit.await_args.args[3]
    assert body['details'][0]['onExecuteRules'][0]['businessRuleToLoad']['instanceId'] == ID
    assert run(catalog.create_catalog_item('ProcessModelTemplates', {
        **fields, 'details': [{**activity, 'onExecuteRules': [{**rule, 'scope': 3}]}],
    }))['submission_state'] == 'not_submitted'
    submit.assert_awaited_once()


def test_quality_detail_reads_exact_edm_names_and_inline_checklist(monkeypatch):
    base = {'InstanceID': ID, 'Name': 'Inspect'}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps({
        **base, 'Organizations': [], 'onExecuteRules': [], 'Checklist': {'ChecklistEntries': []},
    })])
    monkeypatch.setattr(process_context, 'request', read)
    result = run(catalog.get_catalog_item('ActivityTemplates', instance_id=ID,
                                         detail_fields=['Organizations', 'OnExecuteRules', 'Checklist']))
    assert result['complete'] and result['data']['Checklist']['ChecklistEntries'] == []
    assert read.await_args.kwargs['params'] == {
        '$select': 'InstanceID,Name,Organizations,onExecuteRules,Checklist',
        '$expand': 'onExecuteRules,Checklist($expand=ChecklistEntries)',
    }


def test_triage_configuration_resolves_owner_role_and_fixed_checklist(monkeypatch):
    lookup = AsyncMock(side_effect=[
        {'Name': 'Operator', 'InstanceID': ID, 'IsFrozen': False},
        {'Name': 'Reviewer', 'InstanceID': ID, 'IsFrozen': False},
    ])
    monkeypatch.setattr(catalog, '_identity_record', lookup)
    resolve = AsyncMock(side_effect=[
        {'Name': 'Inspect', 'InstanceID': ID, 'Revision': 'B'}, {'Name': 'Rule', 'InstanceID': ID},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    detail = {'toCategory': 2, 'owner': {'name': 'Operator'}, 'role': {'name': 'Reviewer'},
              'checklistTemplate': {'name': 'Inspect', 'revision': 'B'}}
    fields = {'triageSpecDetails': [detail], 'businessRules': [{'name': 'Rule'}]}
    asyncio.run(catalog._check_catalog_references('TriageSpecs', fields))
    assert [call.args[0] for call in lookup.await_args_list] == ['Employees', 'Roles']
    assert resolve.await_args_list[0].args == ('ChecklistTemplates', {'Name': 'Inspect', 'Revision': 'B'})
    assert detail['checklistTemplate']['revision'] == 'B' and detail['checklistTemplate']['useROR'] is False
    with pytest.raises(ValueError, match='类别不能重复'):
        catalog._validate_quality_definition({'triageSpecDetails': [detail, detail]}, 'POST', {})


def test_identity_catalog_projects_server_rows_and_blocks_sensitive_fields(monkeypatch):
    row = {'Name': 'Operator', 'InstanceID': ID, 'Password': 'not-for-display'}
    read = AsyncMock(side_effect=[json.dumps({'value': [row]}), json.dumps(row)])
    monkeypatch.setattr(process_context, 'request', read)
    contract = AsyncMock()
    monkeypatch.setattr(catalog, '_contract', contract)
    listed = run(catalog.list_catalog_items('Employees'))
    result = run(catalog.get_catalog_item('Employees', instance_id=ID))
    assert listed['rows'] == [result['data']] == [{'Name': 'Operator', 'InstanceID': ID}]
    assert all(call.kwargs['params']['$select'] == 'InstanceID,Name' for call in read.await_args_list)
    for call in (catalog.create_catalog_item('Employees', {'name': 'Operator', 'docManagerPassword': 'test'}),
                 catalog.update_catalog_item('ESigRequirements', ID, 'Sign', {'name': 'New'}),
                 catalog.update_catalog_item('Roles', ID, 'Role', {'employeeLoginInfo': {}}),
                 catalog.update_catalog_item('ShopFloorSettingses', ID, 'Settings', {'owner': {}}),
                 catalog.update_catalog_item('ShopFloorSettingses', ID, 'Settings', {'aiServerToken': 'test'})):
        assert run(call)['submission_state'] == 'not_submitted'
    contract.assert_not_awaited()


def test_identity_metadata_update_verifies_only_explicit_fields(monkeypatch):
    schema = {'type': 'object', 'required': ['name'], 'properties': {
        'name': {'type': 'string'}, 'description': {'type': 'string'}, 'notes': {'type': 'string'},
    }}
    operation = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/Employees/{key}', operation, {})))
    before = {'Name': 'Operator', 'InstanceID': ID, 'Description': 'Old', 'IsFrozen': False, 'InstanceLocked': False}
    after = {**before, 'Description': 'New', 'Password': 'test-only'}
    read = AsyncMock(side_effect=[json.dumps(before), json.dumps(after)])
    monkeypatch.setattr(process_context, 'request', read)
    update = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    monkeypatch.setattr(catalog, 'request', update)
    result = run(catalog.update_catalog_item('Employees', ID, 'Operator', {'Description': 'New'}))
    assert result['verified'] and result['field_checks'] == {'Description': True}
    assert 'Password' not in result['readback']
    assert update.await_args.args == ('PUT', '/api/Employees/' + ID)
    assert update.await_args.kwargs['body'] == {'name': 'Operator', 'description': 'New'}

    read.side_effect = [json.dumps({**before, 'InstanceLocked': True})]
    assert run(catalog.update_catalog_item('Employees', ID, 'Operator', {'Description': 'New'}))['submission_state'] == 'not_submitted'
    update.assert_awaited_once()


def test_identity_definition_create_allows_only_name_description_and_notes(monkeypatch):
    schema = {'type': 'object', 'required': ['name'], 'properties': {
        'name': {'type': 'string'}, 'notes': {'type': 'string'},
    }}
    operation = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('POST', '/api/ESigMeanings', operation, {})))
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit_managed', submit)
    assert run(catalog.create_catalog_item('ESigMeanings', {'name': 'Review', 'notes': 'Reviewed'})) == {}
    assert run(catalog.create_catalog_item('ESigMeanings', {'name': 'Review', 'eSigReqDetails': []}))['submission_state'] == 'not_submitted'
    submit.assert_awaited_once()


def test_role_permissions_write_reads_configuration_without_nested_credentials(monkeypatch):
    schema = {'type': 'object', 'properties': {
        'name': {'type': 'string'}, 'permissions': {'type': 'array', 'items': {
            'type': 'object', 'properties': {'name': {'type': 'string'}, 'permissionType': {'type': 'integer'}},
        }},
    }}
    operation = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/Roles/{key}', operation, {})))
    base = {'Name': 'Review', 'InstanceID': ID, 'IsFrozen': False, 'InstanceLocked': False}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps({
        **base, 'Permissions': [{'Name': 'Sample', 'PermissionType': 1, 'Password': 'hidden'}],
    })])
    monkeypatch.setattr(process_context, 'request', read)
    write = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    monkeypatch.setattr(catalog, 'request', write)
    result = run(catalog.update_catalog_item('Roles', ID, 'Review', {
        'permissions': [{'name': 'Sample', 'permissionType': 1}],
    }))
    assert result['submission_state'] == 'acknowledged'
    assert result['readback_details_complete'] and result['verified']
    assert result['collection_checks'] == {'Permissions': True}
    assert result['readback']['Permissions'] == [{'Name': 'Sample', 'PermissionType': 1}]
    assert read.await_args.kwargs['params'] == {
        '$select': 'InstanceID,Name,Permissions', '$expand': 'Permissions',
    }
    write.assert_awaited_once()


def test_managed_delete_skips_submission_for_locked_instance(monkeypatch):
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('DELETE', '/api/EmployeeGroups/{key}', {}, {})))
    read = AsyncMock(return_value=json.dumps({
        'Name': 'Group', 'InstanceID': ID, 'IsFrozen': False, 'InstanceLocked': True,
    }))
    monkeypatch.setattr(process_context, 'request', read)
    write = AsyncMock()
    monkeypatch.setattr(catalog, 'request', write)
    assert run(catalog.delete_catalog_item('EmployeeGroups', ID, 'Group'))['submission_state'] == 'not_submitted'
    write.assert_not_awaited()


def test_employee_group_verifies_membership_removal_by_original_instance(monkeypatch):
    name = {'type': 'string'}
    ref = {'type': 'object', 'properties': {'instanceId': name, 'name': name}}
    schema = {'type': 'object', 'properties': {'name': name, 'entries-Expanded': {
        'type': 'array', 'items': {'type': 'object', 'properties': {
            'key': ref, 'value': ref, 'index': {'type': 'integer'}, 'listItemAction': name,
        }},
    }}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/EmployeeGroups/{key}', op, {})))
    employee_id = '00000000000000de'
    base = {'InstanceID': ID, 'Name': 'Operators', 'IsFrozen': False, 'InstanceLocked': False}
    prior = {**base, 'Entries': [{'InstanceId': employee_id, 'Name': 'Operator'}]}
    after = {**base, 'Entries': []}
    read = AsyncMock(side_effect=[json.dumps(prior), json.dumps(after)])
    monkeypatch.setattr(process_context, 'request', read)
    write = AsyncMock(return_value='✅ PUT succeeded (HTTP 204, empty body).')
    monkeypatch.setattr(catalog, 'request', write)
    details = {'entries-Expanded': [{'listItemAction': 'delete', 'key': {'instanceId': employee_id}, 'index': 0}]}
    result = run(catalog.update_catalog_item('EmployeeGroups', ID, 'Operators', details))
    assert result['submission_state'] == 'acknowledged' and result['verified']
    assert result['collection_checks'] == {'Entries': True}
    assert '$expand' not in read.await_args.kwargs['params']
    write.assert_awaited_once()
    read.side_effect = [json.dumps({**prior, 'Entries@odata.nextLink': '/next'})]
    result = run(catalog.update_catalog_item('EmployeeGroups', ID, 'Operators', details))
    assert result['submission_state'] == 'not_submitted'
    write.assert_awaited_once()


def test_esig_rules_resolve_meaning_role_and_cosigner(monkeypatch):
    role = '00000000000000aa'
    cosigner = '00000000000000bb'
    lookup = AsyncMock(side_effect=[
        {'Name': 'Approve', 'InstanceID': ID, 'IsFrozen': False},
        {'Name': 'Reviewer', 'InstanceID': role, 'IsFrozen': False},
        {'Name': 'Cosigner', 'InstanceID': cosigner, 'IsFrozen': False},
    ])
    monkeypatch.setattr(catalog, '_identity_record', lookup)
    detail = {'meaning': {'name': 'Approve'}, 'role': {'name': 'Reviewer'}, 'cosignerRole': {'name': 'Cosigner'},
              'signatureCount': 2, 'verificationMethod': 1}
    asyncio.run(catalog._check_personnel_references('ESigRequirements', {'name': 'Authorization', 'eSigReqDetails': [detail]}))
    assert [call.args[0] for call in lookup.await_args_list] == ['ESigMeanings', 'Roles', 'Roles']
    assert detail['meaning']['instanceId'] == ID and detail['cosignerRole']['instanceId'] == cosigner
    with pytest.raises(ValueError, match='signatureCount'):
        catalog._validate_personnel_definition('ESigRequirements', {
            'eSigReqDetails': [{**detail, 'signatureCount': 0}],
        }, 'PUT', {})


def test_employee_role_change_rejects_other_employee_context():
    fields = {'name': 'Operator', 'roles': [{'employee': {'name': 'Other'}, 'role': {'name': 'Reviewer'}}]}
    with pytest.raises(ValueError, match='父对象'):
        asyncio.run(catalog._check_personnel_references('Employees', fields, {'InstanceID': ID}))


def test_training_group_resolves_fixed_requirement_and_preserves_explicit_ror(monkeypatch):
    lookup = AsyncMock(side_effect=[
        {'Name': 'Safety', 'Revision': '02', 'InstanceID': ID},
        {'Name': 'Quality', 'Revision': '03', 'InstanceID': '00000000000000aa', 'IsRevOfRcd': True},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', lookup)
    fixed = {'name': 'Safety', 'revision': '02'}
    current = {'name': 'Quality', 'useROR': True}
    fields = {'name': 'Group', 'entries-Expanded': [
        {'listItemAction': 'add', 'value': fixed}, {'listItemAction': 'add', 'value': current},
    ]}
    asyncio.run(catalog._check_catalog_references('TrainingReqGroups', fields))
    assert fixed == {'name': 'Safety', 'revision': '02', 'instanceId': ID, 'useROR': False}
    assert current == {'name': 'Quality', 'useROR': True}
    assert [call.args[:2] for call in lookup.await_args_list] == [
        ('TrainingRequirements', {'Name': 'Safety', 'Revision': '02'}),
        ('TrainingRequirements', {'Name': 'Quality', 'UseROR': True}),
    ]


def test_training_group_returns_inherited_entries_and_checks_subgroups(monkeypatch):
    base = {'InstanceID': ID, 'Name': 'Group'}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps({
        **base, 'Entries': [], 'ResolvedEntries': [{'Name': 'Safety', 'Revision': '02'}],
    })])
    monkeypatch.setattr(process_context, 'request', read)
    result = run(catalog.get_catalog_item('TrainingReqGroups', instance_id=ID,
                                         detail_fields=['Entries', 'ResolvedEntries']))
    assert result['complete'] and result['data']['ResolvedEntries'][0]['Revision'] == '02'
    assert read.await_args.kwargs['params'] == {'$select': 'InstanceID,Name,Entries,ResolvedEntries'}
    with pytest.raises(ValueError, match='循环层级'):
        asyncio.run(catalog._check_catalog_references('TrainingReqGroups', {'groups': [{'name': 'Group'}]}, base))


def test_shop_floor_workflow_and_start_reason_are_resolved_before_submission(monkeypatch):
    text = {'type': 'string'}
    ref = {'type': 'object', 'properties': {'name': text, 'revision': text}}
    schema = {'type': 'object', 'properties': {'name': text, 'workflow': ref, 'startReason': ref}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('PUT', '/api/ShopFloorSettingses/{key}', op, {})))
    current = {'InstanceID': ID, 'Name': 'Settings', 'Workflow': None, 'StartReason': None,
               'IsFrozen': False, 'InstanceLocked': False}
    monkeypatch.setattr(catalog, '_identity_record', AsyncMock(return_value=current))
    lookup = AsyncMock(side_effect=[
        {'Name': 'Normal', 'InstanceID': '00000000000000ac'},
        {'Name': 'Route', 'Revision': '02', 'InstanceID': '00000000000000ab'},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', lookup)
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, '_submit_managed', submit)
    run(catalog.update_catalog_item('ShopFloorSettingses', ID, 'Settings', {
        'workflow': {'name': 'Route', 'revision': '02'}, 'startReason': {'name': 'Normal'},
    }))
    assert [call.args[0] for call in lookup.await_args_list] == ['StartReasons', 'Workflows']
    body = submit.await_args.args[3]
    assert body['workflow']['instanceId'] == '00000000000000ab' and body['workflow']['useROR'] is False
    assert body['startReason']['instanceId'] == '00000000000000ac'


def test_release_reason_count_uses_existing_modeling_entity(monkeypatch):
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('GET', '/api/ReleaseReasons/$count', {}, {})))
    count = AsyncMock(return_value='13')
    monkeypatch.setattr(catalog, 'request', count)
    assert run(catalog.count_catalog_items('ReleaseReasons')) == 13
    count.assert_awaited_once()
    assert count.await_args.args == ('GET', '/api/ReleaseReasons/$count')


def test_job_model_resolves_stage_checklist_and_transition_references(monkeypatch):
    lookup = AsyncMock(side_effect=[
        {'Name': 'Inspect', 'InstanceID': ID},
        {'Name': 'Measurements', 'Revision': 'A', 'InstanceID': '00000000000000ac'},
        {'Name': 'Repair', 'InstanceID': '00000000000000ad'},
    ])
    monkeypatch.setattr(process_context.ReadContext, 'resolve', lookup)
    stage = {'stage': {'name': 'Inspect'}, 'checklist': [
        {'checklistId': 'Measure', 'instruction': 'Measure', 'dataCollectionDef': {'name': 'Measurements', 'revision': 'A'}},
    ], 'toStages': [{'toStage': {'name': 'Repair'}}]}
    asyncio.run(catalog._check_catalog_references('JobModels', {'details-Expanded': [
        {'listItemAction': 'add', 'value': stage},
    ]}))
    assert [call.args[0] for call in lookup.await_args_list] == ['JobStages', 'DataCollectionDefs', 'JobStages']
    assert stage['checklist'][0]['dataCollectionDef']['useROR'] is False
    assert stage['toStages'][0]['toStage']['instanceId'] == '00000000000000ad'


def test_job_order_resolves_resources_and_technicians_and_rejects_runtime_status(monkeypatch):
    resolve = AsyncMock(side_effect=[
        {'Name': 'Repair Model', 'InstanceID': ID},
        {'Name': 'Press', 'InstanceID': '00000000000000ac'},
    ])
    employee = AsyncMock(return_value={'Name': 'Tech', 'InstanceID': '00000000000000ad', 'IsFrozen': False})
    monkeypatch.setattr(process_context.ReadContext, 'resolve', resolve)
    monkeypatch.setattr(catalog, '_identity_record', employee)
    fields = {'jobModel': {'name': 'Repair Model'}, 'details': [{'resource': {'name': 'Press'}}],
              'technicians': [{'technician': {'name': 'Tech'}}]}
    asyncio.run(catalog._check_catalog_references('JobOrders', fields))
    assert [call.args[0] for call in resolve.await_args_list] == ['JobModels', 'Resources']
    assert employee.await_args.args[0] == 'Employees'
    assert fields['technicians'][0]['technician']['instanceId'] == '00000000000000ad'
    with pytest.raises(ValueError, match='JobTxn'):
        catalog._validate_repair_fields('JobOrders', {'technicians': [
            {'technician': {'name': 'Tech'}, 'clockOnCount': 1},
        ]}, 'PUT', {}, {})


def test_job_model_detail_reads_checklist_and_transitions(monkeypatch):
    base = {'InstanceID': ID, 'Name': 'Repair Model'}
    model = {**base, 'Details': [{'Checklist': [], 'ToStages': []}]}
    read = AsyncMock(side_effect=[json.dumps(base), json.dumps(model)])
    monkeypatch.setattr(process_context, 'request', read)
    result = run(catalog.get_catalog_item('JobModels', instance_id=ID, include_details=True))
    assert result['complete'] and result['data']['Details'] == model['Details']
    assert read.await_args.kwargs['params'] == {'$expand': 'Details($expand=Checklist,ToStages)'}


def test_job_control_lookup_failure_prevents_create_request(monkeypatch):
    operation = {'requestBody': {'content': {'application/json': {'schema': {
        'type': 'object', 'required': ['name'], 'properties': {'name': {'type': 'string'}},
    }}}}}
    monkeypatch.setattr(catalog, '_contract',
                        AsyncMock(return_value=('POST', '/api/JobControls', operation, {})))
    read = AsyncMock(return_value='❌ HTTP 400 Error\nErrorCode 2424886 querying JobControl')
    monkeypatch.setattr(process_context, 'request', read)
    write = AsyncMock()
    monkeypatch.setattr(catalog, 'request', write)
    result = run(catalog.create_catalog_item('JobControls', {'name': 'Control'}))
    assert result['submission_state'] == 'not_submitted' and '2424886' in result['error']
    write.assert_not_awaited()
