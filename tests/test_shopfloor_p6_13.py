import csv
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_8 import group, env, prepare, plan_ids, run, station, verify, p, CID, PID, STEP


def test_reopen_bounds(group):
    group['rows'][CID]['Status'] = 2
    assert 'error' in prepare('reopen')
    group['rows'][PID]['Status'] = 2
    assert 'error' in prepare('reopen', reason_name=None)
    assert 'error' in prepare('reopen', shipment_destination='X')
    group['preview']['IncludeChildren'] = True
    assert 'error' in prepare('reopen')
    assert not group['writes']


def test_ship_bounds(group):
    group['rows'][CID]['ProductionComplete'] = True
    assert 'error' in prepare('ship')
    group['rows'][PID]['ProductionComplete'] = True
    for args in [dict(shipment_destination=None), dict(reason_name='X'), dict(step_name='S')]:
        assert 'error' in prepare('ship', **args)
    group['preview']['ContainerStatus'] = 1
    assert 'error' in prepare('ship')
    assert not group['writes']


@pytest.mark.parametrize('patch', [dict(MoveAllQty=False),dict(ShipmentDestinationId=STEP),
    dict(Qty=1),dict(TxnId=STEP),dict(MoveHistoryId=STEP),dict(Qty2=2)])
def test_shipment_history_mismatch(group, patch):
    for row in group['rows'].values():
        row['ProductionComplete'] = True
    ids = plan_ids(prepare('ship'))
    assert 'Dock' in p.confirmation_summary(*ids)
    run(station.execute_production_station_transition(*ids))
    group['move'] = patch
    result = run(verify.verify_production_transaction(*ids))
    assert not result['transaction_verified'] and not result['replay_allowed']
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert group['writes'] == ['Ships']


@pytest.mark.parametrize('action',['reopen','ship'])
def test_partial_batch(group,action):
    for row in group['rows'].values():
        row.update(ProductionComplete=True,Status=2 if action=='reopen' else 1)
    group['omit'] = PID
    ids = plan_ids(prepare(action))
    run(station.execute_production_station_transition(*ids))
    result = run(verify.verify_production_transaction(*ids))
    assert not result['transaction_verified'] and not result['replay_allowed']
    assert [m['verified'] for m in result['receipt']['members']] == [True,False]
    for cid in (CID, PID):
        with pytest.raises(ValueError):
            p.ensure_no_unresolved_throughput(cid)


def test_priority_baseline():
    docs = Path(__file__).parents[1] / 'docs'
    with (docs/'shopfloor-p6-13-priorities.csv').open(encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    with (docs/'shopfloor-primary-gaps.csv').open(encoding='utf-8-sig') as f:
        pending = {r['分组'] for r in csv.DictReader(f)}
    assert len(rows) == len({r['分组'] for r in rows}) == 134
    assert {r['分组'] for r in rows if r['分级']=='已接入'} == {'Opens','Ships'}
    from scripts.audit_shopfloor_swagger import PRIMARY
    baseline = {r['分组'] for r in rows}
    assert baseline - PRIMARY.keys() == pending
    assert {r['分组'] for r in rows if r['分级']=='P1'} <= PRIMARY.keys()
    assert all(r['核验重点'] and r['Swagger 根必填字段'] for r in rows)
