"""Exercise the public MCP dispatch against the exported Modeling event envelopes."""
import asyncio
import json
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tools import catalog_events as events, catalog_modeling as catalog
from tools.catalog_maintenance_scope import SUPPLEMENT_EVENTS
from tools import modeling_maintenance as native

KEY = 'a'*16


@lru_cache(maxsize=1)
def contract(group):
    path = Path('tmp/full-swagger') / f'Modeling-{group}.json'
    if not path.exists():
        pytest.skip('requires exported Modeling contract')
    return json.loads(path.read_bytes())


def call(coro):
    return json.loads(asyncio.run(coro))


@pytest.mark.parametrize('entity', sorted(SUPPLEMENT_EVENTS))
@pytest.mark.parametrize('advanced,keyed', [(False,False),(False,True),(True,False),(True,True)])
def test_supplement_event(monkeypatch,entity,advanced,keyed):
    group, kind = SUPPLEMENT_EVENTS[entity]
    doc = contract(group)
    event = 'Load' if keyed else 'New'
    operation = 'advanced_event' if advanced else 'perform_event'
    suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
    route = '/api/'+group+('/{key}' if keyed else '')+'/'+suffix
    target = dict(Name='Fixture',InstanceID=KEY)
    args = dict(event_name=event)
    if keyed:
        args.update(instance_id=KEY, expected_name='Fixture')
        if kind=='RevisionedObjectRef':
            target['Revision']='R1'
            args['expected_revision']='R1'

    async def read(g, method, path):
        assert g==group and method=='POST' and path==route
        op=dict(doc['paths'][path]['post'], declared_context_events=native.context_events(doc))
        return op,doc['components']['schemas']

    monkeypatch.setattr(native,'read_operation_contract',read)
    monkeypatch.setattr(events.extra.connections,'client',lambda:nullcontext(object()))
    lookup = AsyncMock(return_value=target)
    monkeypatch.setattr(events.ReadContext,'get',lookup)
    post = AsyncMock(return_value=json.dumps({'objectToChange':target if keyed else None,
                                              'objectChanges':{'password':'SECRET'}}))
    monkeypatch.setattr(native,'request',post)
    preview = call(catalog.get_catalog_contract(entity,operation,maintenance=True,keyed=keyed,preflight=args))
    assert preview['preflight']['status']=='checks_passed',preview
    assert preview['allowed_events']==[event]
    post.assert_not_awaited()
    result = call(catalog.perform_catalog_maintenance_event(entity,advanced=advanced,key_format='path',**args))
    assert result['submission_state']=='acknowledged',result
    assert 'SECRET' not in str(result) and result['response_scope']=='identity_only'
    assert post.await_args.args==('POST',route.replace('{key}',KEY))
    body=post.await_args.kwargs['body']
    assert body['firstEvent' if advanced else 'event']=={'eventName':event}
    assert len(body)==1+int(keyed)
    if keyed:
        assert body['beforeEventData' if advanced else 'data']['objectToChange']['instanceId']==KEY
        assert lookup.await_count==3 and result['identity_readback_verified']
    assert post.await_count==1


def test_event_boundaries(monkeypatch):
    assert len(SUPPLEMENT_EVENTS)==len({v[0] for v in SUPPLEMENT_EVENTS.values()})==72
    assert not set(SUPPLEMENT_EVENTS).intersection(events.ROUTES.keys() | events.extra.ROUTES.keys())
    post=AsyncMock()
    monkeypatch.setattr(native,'request',post)
    for kw in [dict(fields={'name':'bad'}),dict(parameters=[]),dict(second_event_name='Save'),
               dict(context={}),dict(approved_request='describe'),dict(concrete_entity='Feeders')]:
        result=call(catalog.perform_catalog_maintenance_event('Feeders',event_name='New',**kw))
        assert result['submission_state']=='not_submitted'
    post.assert_not_awaited()
