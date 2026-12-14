"""P5-28 mock-only mutations, including actual MCP dispatch."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from scripts import validate_modeling_p5_28 as review
from tools import catalog_modeling as c, catalog_base_definition as b, collection_modeling, bom_modeling

ID, NEW = '1'*16, '2'*16
BASE = dict(entity=b.ENTITY, direct_definition=True)
FIELDS = dict(description='after')
TARGET = dict(instance_id=ID, expected_revision='A')
SOURCE = dict(InstanceID=ID, Name="D'1", Revision='A', IsRevOfRcd=True, InstanceLocked=False, IsFrozen=False,
              Description='before', Notes='keep', Status=1, ParametricDataDefType=1)
ROW = dict(DefId=ID, Rev='A', CurrentId=ID, DefName="D'1", DataVersion='1', BaseVersion='1', Kind='DataCollectionDef')


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def io(monkeypatch):
    async def contract(g, method, path):
        assert g == b.ENTITY
        schema = dict(type='object', required=['revision','name'], properties={
            k:dict(type='string') for k in ('name','revision','notes','description')})
        schema['properties']['isRevOfRcd'] = dict(type='boolean')
        params = [{'in':'path','name':'key','required':True,'schema':{'type':'string'}}] if method=='PUT' else []
        model = {'$ref':'#/components/schemas/DataCollectionDefEntity'}
        return dict(parameters=params, responses={'200':{}},
                    requestBody={'content':{'application/json':{'schema':model}}}), {'DataCollectionDefEntity':schema}
    read, query = AsyncMock(), AsyncMock()
    submit = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(b.native, 'read_operation_contract', contract)
    monkeypatch.setattr(b.native, 'request', submit)
    monkeypatch.setattr(b.ReadContext, 'get', read)
    async def sql(statement):
        if statement.startswith('SELECT c.IsAbstract'):
            return [dict(IsAbstract='false', DBTableName='DataCollectionDef')]
        return await query(statement)
    monkeypatch.setattr(b, 'query_rows', sql)
    return read, query, submit


def args(op):
    if op == 'create':
        return dict(BASE,fields=dict(FIELDS, name="D'1",revision='A'))
    if op == 'update':
        return dict(BASE,**TARGET,expected_name="D'1",fields=FIELDS)
    return dict(BASE,**TARGET,action='create_revision', name="D'1", revision='B', fields=FIELDS)


@pytest.mark.parametrize('op', sorted(b.METHODS))
def test_round_trip(io, op):
    read, query, send = io
    row = dict(SOURCE, Description='after')
    previous = [ROW]
    after = [dict(ROW, DataVersion='2')]
    pre = [SOURCE, {'value':[SOURCE]}]
    if op == 'create':
        previous = []
        pre = [{'value':[]}]
    if op == 'revise':
        after = [ROW, dict(ROW, DefId=NEW, Rev='B')]
        row.update(InstanceID=NEW, Revision='B', IsRevOfRcd=False)
        pre.append({'value':[]})
    query.side_effect = [previous,previous,after]
    read.side_effect = pre*2 + [{'value':[row]}, {'value':[SOURCE if op=='revise' else row]}, row, SOURCE]
    result = run(getattr(c, op+'_catalog_item')(**args(op)))
    assert result['submission_state']=='acknowledged' and result['revision_verified']
    assert result['instance_id'] == row['InstanceID']
    send.assert_awaited_once()
    assert send.await_args.args == (b.METHODS[op], b.PATH+('/'+ID if op=='update' else ''))
    body = dict(name="D'1", revision=row['Revision'], description='after')
    if op!='update':
        body['isRevOfRcd'] = op=='create'
    assert send.await_args.kwargs['body'] == body
    assert "N'D''1'" in query.await_args.args[0]


@pytest.mark.parametrize('patch', [dict(Kind='UserDataCollectionDef'), dict(Kind='DataPointCollectionDef'),
                                    dict(CurrentId=NEW), dict(DefId=NEW), dict(Rev='B')])
def test_type_or_ror_mismatch(io, patch):
    io[1].return_value = [dict(ROW, **patch)]
    assert run(c.revise_catalog_item(**args('revise')))['submission_state']=='not_submitted'
    io[2].assert_not_awaited()


@pytest.mark.parametrize('fault', ['timeout','wrong_type','conflict','duplicate','changed'])
def test_no_retry_or_fallback(io, fault):
    read, query, submit = io
    query.side_effect = [[], [ROW] if fault=='conflict' else [], [dict(ROW,Kind='Other') if fault=='wrong_type' else ROW]]
    read.side_effect = [{'value':[]}, {'value':[]}, {'value':[SOURCE]* (2 if fault=='duplicate' else 1)},
                        {'value':[SOURCE]}, SOURCE]
    if fault == 'timeout':
        submit.side_effect = TimeoutError('private')
    result = run(c.create_catalog_item(**args('create')))
    assert result['submission_state'] == ('not_submitted' if fault=='conflict' else 'unknown')
    assert 'private' not in str(result) and submit.await_count == int(fault!='conflict')


@pytest.mark.parametrize('drift', ['required', 'readonly', 'abstract', 'table'])
def test_drift_before_submission(io, monkeypatch, drift):
    if drift in ('abstract', 'table'):
        mock = AsyncMock(return_value=[dict(IsAbstract=drift=='abstract', DBTableName='Other' if drift=='table' else 'DataCollectionDef')])
        monkeypatch.setattr(b, 'query_rows', mock)
    else:
        original = b.native.read_operation_contract
        async def changed(*args):
            op, schemas = await original(*args)
            schema = schemas['DataCollectionDefEntity']
            if drift == 'required':
                schema['required'].append('someField')
            else:
                schema['properties']['notes']['readOnly'] = True
            return op, schemas
        monkeypatch.setattr(b.native, 'read_operation_contract', changed)
    result = run(c.create_catalog_item(**args('create')))
    assert result['submission_state']=='not_submitted'
    assert result['stage'] == ('contract' if drift in ('required','readonly') else 'persistent_type')
    io[2].assert_not_awaited()


def test_direct_preflight_mcp(io):
    io[0].return_value = {'value':[]}
    io[1].return_value = []
    with review.prior.prev.session() as (_, invoke):
        info = json.loads(invoke('get_catalog_contract',dict(BASE,operation='create',
                                  preflight=dict(fields=args('create')['fields']))))
        assert info['preflight']['status']=='checks_passed'
        io[2].assert_not_awaited()
        from agent.llm_client import openai_tools
        rows, report = review.reconcile(review.prior.audit.Mapper(openai_tools))
        assert (len(rows), report['covered'], report['remaining']) == (35,3665,171)


@pytest.mark.parametrize('patch', [dict(fields={'isRevOfRcd':True}),dict(fields={'dataPoints':[]}),
    dict(action='set_current'),dict(concrete_entity='UserDataCollectionDefs'),dict(revision='a')])
def test_invalid_direct_args(io, patch):
    assert 'error' in run(c.revise_catalog_item(**(args('revise')|patch)))
    for mock in io:
        mock.assert_not_awaited()


@pytest.mark.parametrize('base,child', [('Bills','BOMs'),('DataCollectionDefs','UserDataCollectionDefs'),
                                        ('DataCollectionDefs','DataPointCollectionDefs')])
def test_revision_plan_checks_id(monkeypatch, io, base, child):
    bom = child=='BOMs'
    module = bom_modeling if bom else collection_modeling
    build = AsyncMock(return_value=dict(target_id=NEW))
    save = Mock(return_value=dict(plan_id='plan',plan_digest='digest'))
    monkeypatch.setattr(module, 'build_bom' if bom else 'build_definition',build)
    monkeypatch.setattr(module,'save_plan',save)
    opts = dict(entity=base,concrete_entity=child,action='create_revision',name='Example',revision='B',
                fields={'changes':{}},**TARGET)
    assert 'error' in run(c.revise_catalog_item(**opts))
    save.assert_not_called()
    build.return_value = dict(target_id=ID)
    out = run(c.revise_catalog_item(**opts))
    assert out['confirmation_required'] and out['submission_state']=='not_submitted'
    assert save.call_args.args[1]['values']['source_revision']=='A'
    io[2].assert_not_awaited()


def test_child_only(monkeypatch):
    target = AsyncMock(side_effect=ValueError('test stop'))
    monkeypatch.setattr(c,'_target',target)
    opts = dict(entity='MaintenanceReqs', action='create_revision',name='Example',revision='B',fields=FIELDS,**TARGET)
    for child in [None,'BOMs','../DateReqs']:
        assert 'error' in run(c.revise_catalog_item(**opts, concrete_entity=child))
    target.assert_not_awaited()
    run(c.revise_catalog_item(**opts, concrete_entity='DateReqs'))
    target.assert_awaited_once_with('DateReqs',ID,'Example','A')
