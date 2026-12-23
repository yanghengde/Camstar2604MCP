import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as catalog, catalog_reads as reads
from scripts.audit_full_swagger import normalized, query_route


def run(call):
    return json.loads(asyncio.run(call))


def test_normalize():
    assert normalized([('PUT','/api/X({key})','X'), ('PUT','/api/X/{key}','X')]) == {'PUT /api/X/{key}':'X'}
    with pytest.raises(ValueError):
        normalized([('PUT','/api/X({key})','X'), ('PUT','/api/X/{key}','Y')])
    assert not query_route('AdHoc','PUT /api/AdHoc/{key}')
    assert query_route('X','PUT /api/X/{key}') == 'update_query_inquiry'


@pytest.mark.parametrize('group', sorted(reads.SUPPLEMENT_FORMS))
def test_supplement_candidates(monkeypatch, group):
    ref, required, model = reads.SUPPLEMENT_FORMS[group]
    schema = {'type':'object', 'required':required, 'properties':{
        'objectToChange':{'$ref':'#/components/schemas/'+ref}}}
    op = {'requestBody':{'content':{'application/json':{'schema':{'$ref':'#/components/schemas/'+model}}}},
          'parameters':[{'name':'selectionValuesExpression','in':'query'}]}
    contract = AsyncMock(return_value=(op, {model:schema}))
    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    row = dict(Name='A', InstanceId='a'*16, Password='SECRET')
    send = AsyncMock(return_value=json.dumps({'ObjectToChange':{'SelectionValuesEx':[row]}}))
    monkeypatch.setattr(catalog, 'request', send)
    maintenance = group.endswith('Maint')
    info = run(catalog.get_catalog_contract(group, 'selection_values', maintenance=maintenance))
    assert info['write_enabled'] is False
    send.assert_not_awaited()
    data = run(catalog.request_catalog_selection_values(group, 'ObjectToChange', maintenance=maintenance))
    assert data['ObjectToChange']['SelectionValuesEx'] == [dict(Name='A',InstanceId='a'*16)]
    assert send.await_args.args == ('POST','/api/'+group+'/RequestSelectionValues')
    assert send.await_args.kwargs['body'] == {}
    assert send.await_args.kwargs['params'] == {'selectionValuesExpression':'ObjectToChange'}
    schema['required'] = ['drift']
    assert 'error' in run(catalog.request_catalog_selection_values(group, 'ObjectToChange', maintenance=maintenance))
    assert 'error' in run(catalog.request_catalog_selection_values(group, 'ObjectToChange', maintenance=not maintenance))
    assert send.await_count == 1


@pytest.mark.parametrize('entity', sorted(reads.SUPPLEMENT))
def test_supplement_reads(monkeypatch, entity):
    fields = reads.identity_fields(entity)
    row = dict(Name='A',InstanceID='b'*16)
    if 'Revision' in fields:
        row['Revision'] = '1'
    extra = dict(row, Password='SECRET')
    fetch = AsyncMock(side_effect=[dict(value=[extra]),extra])
    monkeypatch.setattr(reads.ReadContext,'get',fetch)
    assert run(catalog.list_catalog_items(entity))['rows'] == [row]
    assert run(catalog.get_catalog_item(entity, instance_id=row['InstanceID']))['data'] == row
    assert fetch.await_args.kwargs['params'] == {'$select':','.join(fields)}
    assert 'error' in run(catalog.get_catalog_item(entity, view='deep'))
    assert 'error' in run(catalog.get_catalog_item(entity, include_details=True))
    monkeypatch.setattr(catalog.native, 'read_operation_contract', AsyncMock(return_value=({},{})))
    send = AsyncMock(return_value='1')
    monkeypatch.setattr(catalog, 'request', send)
    assert run(catalog.count_catalog_items(entity)) == 1
    assert send.await_args.args == ('GET','/api/'+entity+'/$count')
    for action in ('delete','create','update','revise'):
        if action in ('create','update') and entity in catalog.basic.ENTITIES:
            assert catalog._route(entity, action)[0] == ('POST' if action == 'create' else 'PUT')
        else:
            with pytest.raises(ValueError):
                catalog._route(entity, action)


def test_no_mfgline_alias():
    assert 'MfgLines' not in reads.SUPPLEMENT_FORMS

def test_shopfloor_supplement_no_duplicate():
    from tools import electronics_transactions as es, shopfloor_transactions as tx
    from scripts.audit_shopfloor_swagger import SELECTION
    saved = es.supplement()
    assert saved['digests'].keys() == saved['selections'].keys()
    assert not (saved['digests'].keys() & (tx.PRIMARY.keys() | es.catalog()['digests'].keys()))
    assert not ({g for g, r in tx.SELECTION_SUPPLEMENT.items() if r['selection']} & SELECTION.keys())
    for group in saved['digests']:
        result = asyncio.run(tx.inspect(group, None, None, False, None, {}, offline=True))
        assert result['route']['primary_bound'] == (group in es.INVENTORY | es.OPERATIONS)
        assert not result['submitted'] and result['contract']['model'] == group
        assert result['selection_field'] == saved['selections'][group][0]


def test_shopfloor_candidate_routes(monkeypatch):
    import hashlib
    from unittest.mock import Mock
    from tools import electronics_transactions as es, shopfloor_transactions as tx, shopfloor_request as req

    saved = es.supplement()
    selections = dict(saved['selections'])
    selections.update({g:r['selection'] for g,r in tx.SELECTION_SUPPLEMENT.items() if r['selection']})
    for group, (field, _, ref) in selections.items():
        root = '/api/'+group
        op = {'requestBody':{'content':{'application/json':{'schema':{'$ref':'#/components/schemas/'+group}}}},
              'parameters':[{'name':'selectionValuesExpression','in':'query'}]}
        prop = {field[0].lower()+field[1:]:{'$ref':'#/components/schemas/'+ref}}
        doc = {'paths':{root:{'post':op}, root+'/RequestSelectionValues':{'post':op}},
               'components':{'schemas':{group:{'properties':prop}}}}
        response = Mock(content=b'reviewed')
        response.json.return_value = doc
        digest = hashlib.sha256(response.content).hexdigest()
        if group in saved['digests']:
            monkeypatch.setitem(saved['digests'],group,digest)
        else:
            monkeypatch.setitem(tx.SELECTION_SUPPLEMENT[group],'sha256',digest)
        for module in (es,tx):
            monkeypatch.setattr(module,'get_client',lambda: Mock(get=AsyncMock(return_value=response)))
            monkeypatch.setattr(module,'get_headers',dict)
        raw = json.dumps({field:{'SelectionValuesEx':[{'Name':'A','InstanceId':'a'*16}],
                                 'RowCount':1,'RecordCount':1}})
        send = AsyncMock(return_value=raw)
        monkeypatch.setattr(req,'request',send)
        result = asyncio.run(tx.inspect(group,None,None,False,None,{},include_candidates=True))
        assert not result['submitted']
        assert send.await_args.args == ('POST',root+'/RequestSelectionValues')
        assert send.await_args.kwargs['body'] == {}
        assert send.await_args.kwargs['params'] == {'selectionValuesExpression':field}
        response.content = b'drift'
        with pytest.raises(ValueError):
            asyncio.run(tx.inspect(group,None,None,False,None,{},include_candidates=True))
        assert send.await_count == 1

def test_audit_inventory():
    from collections import Counter
    from scripts.audit_full_swagger import rows, DOCS, snapshots


    records = json.loads((DOCS/'swagger-supplement.json').read_bytes())
    known = snapshots()
    report = rows('swagger-mcp-audit')
    keys = {(r['模块'],r['分组'],r['归一化操作']) for r in report}
    assert len(keys) == len(report)
    assert {k:len(known[k] | records[k].keys()) for k in known} == {
        'Modeling':780, 'Shopfloor':306, 'Query':75}
    for area, data in records.items():
        for group, record in data.items():
            for op in normalized(record['operations']):
                assert (area,group,op) in keys
    assert Counter(r['状态'] for r in report if r['模块']=='Query') == {'已映射':148,'审批适配':73}
    assert all('({key})' not in op for _, _, op in keys)
    assert all(r['入口'] for r in report if r['状态'] in ('已映射','审批适配'))
    for r in report:
        if r['模块']=='Modeling' and r['分组'] in reads.SUPPLEMENT_FORMS:
            method = r['归一化操作'].split()[0]
            if method=='GET' or r['归一化操作'].endswith('/RequestSelectionValues'):
                assert r['状态']=='已映射'
