import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tools import catalog_maintenance_put as put, catalog_modeling as catalog, catalog_approved as approved
from tools.catalog_maintenance_scope import SUPPLEMENT_EVENTS


def contract(group):
    for path in (Path('tmp/full-swagger') / f'Modeling-{group}.json', Path('tmp/es02') / f'{group}.json'):
        if path.exists():
            return json.loads(path.read_bytes())
    pytest.skip('requires exported Modeling contract')


@pytest.mark.parametrize('entity', sorted(SUPPLEMENT_EVENTS))
def test_package(monkeypatch, entity):
    group, kind = SUPPLEMENT_EVENTS[entity]
    doc = contract(group)
    op = doc['paths'][f'/api/{group}/{{key}}']['put']
    read = AsyncMock(return_value=(op, doc['components']['schemas']))
    monkeypatch.setattr(put.native, 'read_operation_contract', read)
    monkeypatch.setattr(put.extra.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(put, 'snapshot', AsyncMock(return_value=({}, {}, ())))
    send = AsyncMock()
    monkeypatch.setattr(put.native, 'request', send)
    fields = {'comments': 'review', put.ASSIGN: {'name':'Package', 'instanceId':'2'*16}}
    args = dict(instance_id='1'*16, expected_name='Fixture', fields=fields)
    if kind == 'RevisionedObjectRef':
        args['expected_revision'] = 'R1'
    result = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'update', maintenance=True, preflight=args)))
    assert result['allowed_actions'] == [put.ASSIGN, put.REMOVE]
    assert result['preflight']['status'] == 'checks_passed'
    args['fields'] = dict(comments='review', objectChanges={'description':'bad'})
    bad = json.loads(asyncio.run(catalog.update_catalog_maintenance(entity, **args)))
    assert bad['submission_state'] == 'not_submitted'
    send.assert_not_awaited()


@pytest.mark.parametrize('route', sorted(approved.EXTRA_ROUTES))
def test_approved_contract(route):
    g, action, keyed = route
    doc = contract(g)
    method, path = approved.EXTRA_ROUTES[route]
    op = doc['paths'][path][method.lower()]
    approved.validate_path(op, action, keyed)
    assert '200' in op['responses']
    if g in approved.ES_BASE_OBSERVERS:
        required = ['name', 'revision'] if g == 'ES_RDOses' else ['name']
        observer = approved.ES_BASE_OBSERVERS[g][0]
    else:
        _, required, _ = approved.catalog_reads.SUPPLEMENT_FORMS[g]
        observer = g
    schemas = doc['components']['schemas']
    body = None
    if action != 'delete':
        root = approved.native.request_body_schema(op, schemas, method, path)
        assert root['required'] == required
        body = {'description': 'Review'}
        if action == 'revise':
            body['isRevOfRcd'] = False
        for k in required:
            prop = root['properties'][k]
            body[k] = {'name':'Fixture'} if '$ref' in prop else {
                'string':'Fixture', 'integer':1, 'boolean':True, 'number':1}[prop['type']]
    cfg = dict(observer=observer, revision='Fixture' if 'revision' in required else None,
               projection=['Description'], name='Fixture', body=body)
    approved.validate_extra(g, action, cfg)
    approved.validate_body(g, action, cfg, op, schemas, path)


@pytest.mark.parametrize('entity', sorted(approved.EXTRA_REVISE))
def test_approved_revise_lifecycle(monkeypatch, tmp_path, entity):
    import time
    from unittest.mock import Mock
    doc = contract(entity)
    op = doc['paths'][f'/api/{entity}']['patch']
    schemas = doc['components']['schemas']
    stamp = approved.digest([op, schemas])
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(approved, 'CAMSTAR_USERNAME', 'reviewer')
    monkeypatch.setattr(approved.net, 'CAMSTAR_BASE_URL', 'https://camstar.example/Modeling')
    monkeypatch.setattr(approved.native, 'read_operation_contract', AsyncMock(return_value=(op, schemas)))

    source_id = '1' * 16
    new_id = '2' * 16
    before_rows = []
    after_rows = [dict(Name='ItemA', Revision='R2', Description='Rev 2', IsRevOfRcd=False)]
    ror_row = dict(InstanceID=source_id, Name='ItemA', Revision='R1', IsFrozen=False,
                   InstanceLocked=False, IsRevOfRcd=True)
    body = dict(name='ItemA', revision='R2', description='Rev 2', isRevOfRcd=False)
    if entity == 'CIOListProcessors':
        body['listExpression'] = 'Items'
    cfg = dict(
        ticket=f'CHG-{entity}-1', expires=int(time.time()) + 3600,
        base_url='https://camstar.example/Modeling', username='reviewer',
        route=f'PATCH /api/{entity}', name='ItemA', key=None, revision='R2',
        body=body,
        contract=stamp, observer=entity, projection=['Description'],
        before=approved.digest(before_rows), after=approved.digest(after_rows),
        evidence='unit-test', nonce='a' * 64,
    )
    token = approved.digest(cfg)
    (tmp_path / f'{token}.json').write_text(json.dumps(cfg), encoding='utf-8')

    created = {'done': False}

    async def fake_read(client, path, params):
        assert path == f'/api/{entity}'
        if 'IsRevOfRcd eq true' in params['$filter']:
            return dict(value=[ror_row])
        if created['done']:
            return dict(value=[dict(InstanceID=new_id, **after_rows[0])])
        return dict(value=[])

    class FakeClient:
        cookies = {}
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, headers=None, **kwargs):
            assert method == 'PATCH'
            assert url == f'https://camstar.example/Modeling/api/{entity}'
            assert kwargs.get('json') == cfg['body']
            created['done'] = True
            return Mock(status_code=200, content=json.dumps(dict(InstanceID=new_id, Name='ItemA', Revision='R2')).encode())

    monkeypatch.setattr(approved.net, 'client', lambda: FakeClient())
    monkeypatch.setattr(approved.net, 'read', fake_read)
    monkeypatch.setattr(approved.net, 'get_headers', lambda: {'Authorization': 'Basic test'})

    # Missing approved_request is refused
    missing = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1')))
    assert 'error' in missing

    # Describe contract
    described = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'revise', keyed=False, approved_request='describe')))
    assert described['contract'] == stamp and described['method'] == 'PATCH' and described['tool'] == 'revise_catalog_item'

    # Preview with valid token
    preview = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'revise', keyed=False, approved_request=token)))
    assert preview['write_enabled'] is True and preview['submission_state'] == 'not_submitted'

    # Reject wrong source ROR key
    wrong_src = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', '9' * 16, 'R1', approved_request=token)))
    assert wrong_src['submission_state'] == 'not_submitted' and not created['done']

    # Execute approved PATCH
    executed = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1', approved_request=token)))
    assert executed['submission_state'] == 'acknowledged' and executed['observation_verified'] is True

    # Replay with same ticket is blocked
    replay = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1', approved_request=token)))
    assert replay['submission_state'] == 'not_submitted' and 'error' in replay


@pytest.mark.parametrize('service,target', [
    ('CIOUserQueryMaint', 'UserQueries'),
    ('ES_DictionaryMaintEx', 'Dictionaries'),
])
def test_named_service_routes_preview(monkeypatch, service, target):
    doc = contract(service)
    schemas = doc['components']['schemas']
    events_list = catalog.native.context_events(doc)

    async def read_op(group, method, path):
        assert group == service
        op = dict(doc['paths'][path][method.lower()])
        if method == 'POST':
            op['declared_context_events'] = events_list
        return op, schemas

    monkeypatch.setattr(catalog.native, 'read_operation_contract', read_op)
    monkeypatch.setattr(put.extra.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(put, 'snapshot', AsyncMock(return_value=({}, {}, ())))
    monkeypatch.setattr(catalog.events, 'verify_target', AsyncMock(return_value=None))
    send = AsyncMock()
    monkeypatch.setattr(catalog.native, 'request', send)

    # 1. Draft New preview
    draft = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'perform_event', maintenance=True, keyed=False, native_scope='draft',
        preflight={'event_name': 'New'})))
    assert draft['native_scope'] == 'draft' and draft['preflight']['status'] == 'checks_passed'

    # 2. Identity Load preview
    ident = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'advanced_event', maintenance=True, keyed=True, native_scope='identity',
        preflight={'event_name': 'Load', 'instance_id': '1' * 16, 'expected_name': 'ItemA'})))
    assert ident['native_scope'] == 'identity' and ident['preflight']['status'] == 'checks_passed'

    # 3. Single-package PUT preview
    pkg = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'update', maintenance=True, keyed=True, native_scope='package',
        preflight={'instance_id': '1' * 16, 'expected_name': 'ItemA',
                   'fields': {'comments': 'assign', put.ASSIGN: {'name': 'Pkg', 'instanceId': '2' * 16}}})))
    assert pkg['identity_entity'] == target and pkg['allowed_actions'] == [put.ASSIGN, put.REMOVE]
    assert pkg['preflight']['status'] == 'checks_passed'
    send.assert_not_awaited()


@pytest.mark.parametrize('service,child,revisioned', [
    ('ES_NDOsMaint', 'Computers', False),
    ('ES_RDOsMaint', 'FeederPlans', True),
])
def test_es_base_maintenance_preview(monkeypatch, service, child, revisioned):
    doc = contract(service)
    schemas = doc['components']['schemas']
    events_list = catalog.native.context_events(doc)

    async def read_op(group, method, path):
        assert group == service
        op = dict(doc['paths'][path][method.lower()])
        if method == 'POST':
            op['declared_context_events'] = events_list
        return op, schemas

    monkeypatch.setattr(catalog.native, 'read_operation_contract', read_op)
    monkeypatch.setattr(put.extra.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(put, 'snapshot', AsyncMock(return_value=({}, {}, ())))
    monkeypatch.setattr(catalog.events, 'verify_target', AsyncMock(return_value=None))
    send = AsyncMock()
    monkeypatch.setattr(catalog.native, 'request', send)

    # Collection New
    draft = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'perform_event', maintenance=True, keyed=False, preflight={'event_name': 'New'})))
    assert draft['preflight']['status'] == 'checks_passed'

    # Keyed Load requires concrete_entity
    load_args = {'event_name': 'Load', 'instance_id': '1' * 16, 'expected_name': 'ItemA'}
    if revisioned:
        load_args['expected_revision'] = 'R1'
    loaded = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'advanced_event', maintenance=True, keyed=True, concrete_entity=child, preflight=load_args)))
    assert loaded['concrete_entity'] == child and loaded['preflight']['status'] == 'checks_passed'

    # Keyed single-package PUT
    put_args = {'instance_id': '1' * 16, 'expected_name': 'ItemA',
                'fields': {'comments': 'assign', put.ASSIGN: {'name': 'Pkg', 'instanceId': '2' * 16}}}
    if revisioned:
        put_args['expected_revision'] = 'R1'
    pkg = json.loads(asyncio.run(catalog.get_catalog_contract(
        service, 'update', maintenance=True, keyed=True, concrete_entity=child, preflight=put_args)))
    assert pkg['concrete_entity'] == child and pkg['allowed_actions'] == [put.ASSIGN, put.REMOVE]
    assert pkg['preflight']['status'] == 'checks_passed'
    send.assert_not_awaited()


@pytest.mark.parametrize('base,child', [('ES_NDOses', 'Computers'), ('ES_RDOses', 'FeederPlans')])
def test_es_read_bases_require_concrete_entity(monkeypatch, base, child):
    listed = json.loads(asyncio.run(catalog.list_catalog_items(base)))
    assert listed['complete'] is False and listed['error_code'] == '2424886' and child in listed['concrete_entities']
    got = json.loads(asyncio.run(catalog.get_catalog_item(base, name='A')))
    assert got['complete'] is False and got['error_code'] == '2424886' and child in got['concrete_entities']
    counted = json.loads(asyncio.run(catalog.count_catalog_items(base)))
    assert counted['complete'] is False and counted['error_code'] == '2424886' and child in counted['concrete_entities']

    row = {'InstanceID': '1' * 16, 'Name': 'A'}
    if base == 'ES_RDOses':
        row['Revision'] = '1'
    fetch = AsyncMock(side_effect=[{'value': [row]}, row])
    monkeypatch.setattr(catalog.catalog_reads.ReadContext, 'get', fetch)
    assert json.loads(asyncio.run(catalog.list_catalog_items(base, concrete_entity=child)))['rows'] == [row]
    assert json.loads(asyncio.run(catalog.get_catalog_item(base, instance_id=row['InstanceID'], concrete_entity=child)))['data'] == row
    monkeypatch.setattr(catalog.native, 'read_operation_contract', AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(catalog, 'request', AsyncMock(return_value='3'))
    assert json.loads(asyncio.run(catalog.count_catalog_items(base, concrete_entity=child))) == 3


def test_cio_list_processor_expression_guard():
    bad = dict(observer='CIOListProcessors', revision='R1', projection=['Description'],
               body=dict(name='P', revision='R1', description='D', listExpression='secret_token_x'))
    with pytest.raises(ValueError):
        approved.validate_extra('CIOListProcessors', 'create', bad)
    good = dict(observer='CIOListProcessors', revision='R1', projection=['Description'],
                body=dict(name='P', revision='R1', description='D', listExpression='Items'))
    approved.validate_extra('CIOListProcessors', 'create', good)


def test_contract_guidance_without_optional_flags():
    # Extended approved entity without approved_request should surface describe guidance instead of blocking.
    rev = json.loads(asyncio.run(catalog.get_catalog_contract('CIOMessageMaps', 'revise', keyed=False)))
    assert rev['write_enabled'] is False and rev['approval_required'] is True
    assert rev['approved_request_hint'] == 'describe' and rev['tool'] == 'revise_catalog_item'
    assert 'revise' in rev['supported_approved_operations']

    upd = json.loads(asyncio.run(catalog.get_catalog_contract('CIOMessageMaps', 'update')))
    assert upd['approval_required'] is True and 'revise' in upd['supported_approved_operations']

    # Restricted maintenance service without native_scope should surface recommended & supported scopes.
    scope_hint = json.loads(asyncio.run(catalog.get_catalog_contract(
        'CIOUserQueryMaint', 'perform_event', maintenance=True, keyed=True)))
    assert scope_hint['write_enabled'] is False and scope_hint['native_scope_required'] is True
    assert scope_hint['recommended_native_scope'] == 'identity'
    assert scope_hint['supported_native_scopes'] == ['draft', 'identity', 'package']

    # Maintenance base queried with non-maintenance operation should name valid ops and concrete children.
    base_err = json.loads(asyncio.run(catalog.get_catalog_contract('ES_NDOsMaint', 'list', maintenance=True)))
    assert 'error' in base_err and 'perform_event' in base_err['error']
    for child in ('Computers', 'FeederSlots', 'Params', 'ProductConversionPlans', 'TDAReasons', 'TDAs'):
        assert child in base_err['error']


def test_approved_handle_reports_certificate_rejected(monkeypatch):
    monkeypatch.setattr(approved.net, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(approved.native, 'read_operation_contract',
                        AsyncMock(side_effect=approved.native.CertificateRejected('tls failed')))
    res = json.loads(asyncio.run(approved.handle('CIOMessageMaps', 'revise', False, 'describe')))
    assert res['submission_state'] == 'not_submitted' and res['write_enabled'] is False
    assert res['error_code'] == 'certificate_verify_failed'
    assert 'CAMSTAR_CONNECTION_CA_FILE' in res['error']


def test_selection_values_default_to_empty_json_object(monkeypatch):
    from tools import container_levels, mfglines, producttypes, queries, workflows

    for mod, fn_name, args, path in (
        (workflows, 'request_workflow_selection_values', ('ObjectToChange',), '/api/Workflows/RequestSelectionValues'),
        (container_levels, 'request_container_level_selection_values', ('ParentLevels',), '/api/ContainerLevels/RequestSelectionValues'),
        (mfglines, 'request_mfgline_selection_values', ('ObjectToChange',), '/api/MfgLines/RequestSelectionValues'),
        (producttypes, 'request_producttype_selection_values', ('ObjectToChange',), '/api/ProductTypes/RequestSelectionValues'),
    ):
        mock_req = AsyncMock(return_value='{}')
        monkeypatch.setattr(mod, 'request', mock_req)
        asyncio.run(getattr(mod, fn_name)(*args))
        assert mock_req.await_args.args == ('POST', path)
        assert mock_req.await_args.kwargs['body'] == {}

    mock_q = AsyncMock(return_value='{}')
    monkeypatch.setattr(queries, 'request_query', mock_q)
    asyncio.run(queries.request_query_selection_values('ContainerInfoInquiry', 'Container'))
    assert mock_q.await_args.kwargs['body'] == {}


def test_maint_service_name_hints_and_reason_cross_guidance():
    from tools import production_basics, quality

    for svc, entity in (('WorkflowMaint', 'Workflows'), ('ProductMaint', 'Products')):
        res = json.loads(asyncio.run(catalog.get_catalog_contract(svc, 'update', maintenance=True)))
        assert entity in res['error'] and 'maintenance=true' in res['error']

    dc_res = json.loads(asyncio.run(catalog.get_catalog_contract('DataCollectionDefMaint', 'list', maintenance=True)))
    assert 'perform_event' in dc_res['error']
    assert 'UserDataCollectionDefs' in dc_res['error'] and 'DataPointCollectionDefs' in dc_res['error']

    assert 'list_quality_references' in asyncio.run(production_basics.list_production_reasons('loss'))
    q_err = json.loads(asyncio.run(quality.list_quality_references('hold')))
    assert 'list_production_reasons' in q_err['error']


def test_deep_qa_routing_fixes():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools

    tools = asyncio.run(register_tools())
    for prompt, expected in (
        ('列出系统里前 5 个角色（Roles）定义', 'list_catalog_items'),
        ('查询独立数据采集定义 DataCollectionDefs 的创建契约，不要创建', 'get_catalog_contract'),
        ('查询 DataCollectionDefMaint 的原生维护契约，它支持哪些具体子类？不要执行', 'get_catalog_contract'),
        ('说明如何对比同一产品不同版本的配置差异，不要修改', 'compare_modeling_versions'),
    ):
        names = {t['function']['name'] for t in select_tools(tools, [{'role': 'user', 'content': prompt}])}
        assert expected in names, (prompt, expected)
