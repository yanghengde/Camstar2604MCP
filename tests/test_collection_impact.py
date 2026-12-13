import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import collection_impact as ci, data_collection, process_context


DID, BID, OTHER, SPEC, ROW = (c * 16 for c in 'abcde')
OBJ = {'InstanceID': DID, 'Name': 'Measure', 'Revision': '1', 'IsRevOfRcd': True,
       'IsFrozen': False, 'InstanceLocked': False, 'Base': {'InstanceId': BID}}
TOKEN = {'DataCollectionDefId': DID, 'DataCollectionDefBaseId': BID, 'DataCollectionDefRevision': '1',
         'DataCollectionDefName': 'Measure', 'RevOfRcdId': DID, 'CurrentRevision': '1',
         'IsFrozen': 'false', 'ChangeCount': '2', 'BaseCount': '1'}
LINK = {'RowId': ROW, 'OwnerId': SPEC, 'FixedId': DID, 'BaseId': ci.ZERO, 'SpecName': 'Cut',
        'SpecRevision': 'A', 'TxnToUse': '2200', 'Required': 'false', 'Sequence': '1', 'CurrentContainers': '0'}
HISTORY = dict(DataCollectionDefId=DID, SPCChartDefGroupId='', PointHistory='0', PointDetails='0',
               CollectionHistory='0', GroupHistory='0', ResourceHistory='0', SPCAnnotations='0',
               CompletedMaintenance='0', ActivityTemplates='0')


def inspect(**kwargs):
    return json.loads(asyncio.run(data_collection.get_data_collection_details(view='change_impact', **kwargs)))


@pytest.fixture
def offline(tmp_path, monkeypatch):
    for module in (ci.collection_modeling, ci.collection_submission, ci.resource_execution):
        monkeypatch.setattr(module, 'PLAN_DB', tmp_path / (module.__name__ + '.db'))
    state = {'obj': OBJ, 'token': TOKEN, 'history': HISTORY, 'user': True, 'point': False}

    async def read(method, path, params=None, **kwargs):
        assert method == 'GET'
        if path == '/api/DataCollectionDefs/' + DID:
            return json.dumps(state['obj'])
        if path == '/api/DataCollectionDefs':
            return json.dumps({'value': [state['obj']]})
        assert path in ('/api/UserDataCollectionDefs', '/api/DataPointCollectionDefs')
        assert params['$filter'] == f"InstanceID eq '{DID}'"
        typed = state['point' if 'Point' in path else 'user']
        return json.dumps({'value': [state['obj']] if typed else []})

    async def sql(query):
        assert query.startswith('SELECT ') and DID in query and 'Measure' not in query
        if 'BaseCount' in query:
            return [state['token']]
        if 'PointHistory' in query:
            return [state['history']]
        source = next(s for s in ci.SOURCES if f'FROM {s} t ' in query)
        if source == state.get('deny'):
            raise ValueError('private response')
        return state.get(source, [])

    monkeypatch.setattr(process_context, 'request', read)
    monkeypatch.setattr(ci, 'query_rows', sql)
    return state


@pytest.mark.parametrize('current', [True, False])
def test_reference_rows_and_ror(offline, current):
    if not current:
        offline.update(obj=dict(OBJ, IsRevOfRcd=False), token=dict(TOKEN, RevOfRcdId=OTHER, CurrentRevision='2'))
    offline['TxnMap'] = [LINK, dict(LINK, RowId=OTHER, FixedId='', BaseId=BID, Required='true')]
    result = inspect(kind='base', name='Measure', revision='1')
    assert result['complete'] and result['decision'] == 'review_required'
    assert result['target']['kind'] == 'user'
    assert result['reference_rows'] == dict(fixed=1, follow_ror=1, using_this_revision=1+int(current), complete=True)
    fixed, ror = result['checks']['TxnMap']['evidence']
    assert fixed['uses_target_now'] and not fixed['required'] and fixed['current_containers'] == 0
    assert ror['mode'] == 'ror' and ror['uses_target_now'] == current and ror['required']


def test_point_by_ror_and_history(offline):
    offline.update(point=True, user=False, history=dict(HISTORY, GroupHistory='1'))
    result = inspect(kind='point', name='Measure', use_ror=True)
    assert result['target']['kind'] == 'point'
    assert result['checks']['history_and_spc']['evidence']['GroupHistory'] == 1
    assert inspect(kind='user', instance_id=DID)['unknown'] == ['identity']
    assert 'error' in inspect(instance_id=DID, use_ror=True)


@pytest.mark.parametrize('fields', [
    {'user': False}, {'point': True}, {'obj': dict(OBJ, **{'@odata.nextLink': 'more'})},
    {'token': dict(TOKEN, RevOfRcdId=OTHER)}, {'token': dict(TOKEN, DataCollectionDefBaseId=OTHER)},
    {'token': dict(TOKEN, DataCollectionDefName='other')},
])
def test_ambiguous_identity(offline, fields):
    offline.update(fields)
    assert inspect(instance_id=DID)['unknown'] == ['identity']


@pytest.mark.parametrize('links', [[dict(LINK, BaseId=BID)], [dict(LINK, FixedId=OTHER)],
                                   [LINK, LINK], [LINK] * (ci.LIMIT+1), [dict(LINK, CurrentContainers='-1')]])
def test_bad_refs_not_empty(offline, links):
    offline['TxnMap'] = links
    result = inspect(instance_id=DID)
    assert result['unknown'] == ['TxnMap'] and not result['reference_rows']['complete']
    assert result['decision'] == 'unknown'


def test_failure_preserves_other_sources(offline):
    offline.update(deny='TaskItem', MaintenanceReq=[LINK], history=dict(HISTORY, ResourceHistory='-1'))
    result = inspect(instance_id=DID)
    assert result['checks']['MaintenanceReq']['status'] == 'found'
    assert result['unknown'] == ['TaskItem', 'history_and_spc']
    assert not result['complete'] and 'private' not in json.dumps(result)


def test_changed_token_and_lock(offline, monkeypatch):
    offline['obj'] = dict(OBJ, InstanceLocked=True)
    monkeypatch.setattr(ci, 'version_token', AsyncMock(side_effect=[TOKEN, dict(TOKEN, BaseCount='2')]))
    result = inspect(instance_id=DID)
    assert result['decision'] == 'blocked' and 'protection' in result['blockers']
    assert result['unknown'] == ['stability'] and not result['reference_rows']['complete']


def test_pending_plans_scoped_to_environment(offline):
    modeling = ci.CAMSTAR_BASE_URL.rstrip('/')
    shopfloor = ci.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/')
    def save(module, name, snapshot, state='unknown'):
        with module.db_connect() as db:
            db.execute('INSERT INTO plans (id,state,payload) VALUES (?,?,?)',
                       (name, state, json.dumps({'snapshot': snapshot})))
    save(ci.collection_modeling, 'revision', dict(kind='user', environment=modeling, target_id=OTHER, name='Measure'))
    save(ci.collection_modeling, 'bind', dict(kind='binding', environment=modeling, definition=OBJ))
    save(ci.collection_modeling, 'ignored', dict(kind='binding', environment='other', definition=OBJ))
    snap = {'environment': shopfloor, 'body': {'dataCollectionDef': {'instanceId': DID}}}
    save(ci.collection_submission, 'ignored', snap, 'ready')
    save(ci.collection_submission, 'collect', snap, 'in_flight')
    save(ci.resource_execution, 'device', {'environments': ci.resource_execution.environments(),
                                           'resources': ['definition:' + DID]})
    result = inspect(instance_id=DID)
    assert result['blockers'] == ['modeling_plans', 'container_plans', 'resource_plans']
    assert result['decision'] == 'blocked'
    assert {row['plan_id'] for k in result['blockers'] for row in result['checks'][k]['evidence']} == {
        'revision', 'bind', 'collect', 'device'}


def test_summary_does_not_store_identities(offline, monkeypatch):
    from scripts import validate_collection_impact as acceptance
    monkeypatch.setattr(acceptance, 'list_data_collections', AsyncMock(return_value=json.dumps(
        {'complete': True, 'rows': [OBJ]})))
    result = asyncio.run(acceptance.validate())
    assert result['complete'] and result['kinds'] == {'user': 1}
    assert DID not in json.dumps(result) and 'Measure' not in json.dumps(result)
