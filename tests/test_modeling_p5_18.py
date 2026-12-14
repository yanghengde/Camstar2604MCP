"""P5-18 fake HTTPS Modeling API. No real profiles, persistence or permissions."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from scripts import validate_modeling_p5_18 as review
from tools import catalog_modeling as c, catalog_special as s

ID, REF = 'a'*16, 'b'*16
NAME, ALIAS = 'Example', 'FAKE_PROFILE'
ROUTES = [(g, 'create') for g in sorted(s.CREATE)] + [(g, 'update') for g in sorted(s.UPDATE)]
LINK = dict(name='private', instanceId=REF)
PROFILES = {
    s.EXT: dict(srcApplication='private', srcLevel='Level', srcModule='Module'),
    s.GROUP: dict(domainName='private', fullName='Example group'),
    s.SIGN: {k: LINK for k in s.REFS},
    s.LOG: dict(resource=LINK, logEntryTypeGroup=LINK),
    s.SUMMARY: dict(sourceSchema='dbo', sourceTable='Samples', columns=['Label','Quantity'],
                    targetSchema='dbo', targetTableName='Reports'),
    s.IMAGE: dict(identifier='https://private.invalid/picture.png'),
}


def configure(monkeypatch, g, op, **overrides):
    profile = dict(entity=g, name=NAME)
    args = dict(entity=g, fields=dict(description='New'), special_profile=ALIAS)
    if op == 'create':
        args['fields']['name'] = NAME
        profile['settings'] = PROFILES[g]
        if g == s.IMAGE:
            args['fields']['revision'] = profile['revision'] = 'A'
    else:
        profile['instance_id'] = ID
        args.update(instance_id=ID, expected_name=NAME)
    monkeypatch.setenv(s.PREFIX + ALIAS, json.dumps({**profile, **overrides}))
    return args


def call(op, args):
    func = c.create_catalog_item if op=='create' else c.update_catalog_item
    return json.loads(asyncio.run(func(**args)))


@pytest.fixture
def mes(monkeypatch):
    schemas = json.loads((Path(__file__).parent/'fixtures/catalog_change_fields.json').read_text('utf8'))
    async def contract(g, method, path):
        schema = schemas['contracts'][g]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, {}
    monkeypatch.setattr(c.native, 'read_operation_contract', contract)
    monkeypatch.setattr(s.net, 'CAMSTAR_BASE_URL', 'https://mes.invalid/Modeling')
    monkeypatch.setattr(s.net, 'get_headers', lambda: {'Authorization':'Bearer dummy'})
    state = dict(writes=[], gets=[], exists=False, after={}, before={}, reply={'success':True}, schemas=schemas['contracts'])
    def handle(req):
        assert req.url.host=='mes.invalid'
        path = req.url.path
        g = path.split('/')[3]
        if req.method != 'GET':
            state['writes'].append((req.method, path, json.loads(req.content)))
            if state.get('timeout'):
                raise httpx.ReadTimeout('private')
            return httpx.Response(200, json=state['reply'])
        state['gets'].append(path)
        if g in ('Resources','ESigRequirements','LogEntryTypeGroups'):
            ref = dict(Name='private', InstanceID=state.get('ref',REF))
            return httpx.Response(200, json=ref if path.endswith('/'+REF) else {'value':[ref]})
        if path.endswith('/'+g):
            items = [dict(Name=NAME, InstanceID=ID)] if state['exists'] or state['writes'] else []
            return httpx.Response(200, json={'value':items})
        assert path.endswith('/'+ID)
        record = dict.fromkeys(req.url.params['$select'].split(','))
        record.update(InstanceID=ID,Name=NAME,IsFrozen=False,InstanceLocked=False,Notes='same',Description='old')
        record.update(state['before'])
        if state['writes']:
            for k,v in state['writes'][0][2].items():
                record[s.column(k)] = dict(Name=v['name'],InstanceId=v['instanceId']) if isinstance(v,dict) else v
            if g==s.SIGN and not state['exists']:
                for op in s.OPS:
                    record[op.title()+'ReqClearInherit'] = False
                    record['Resolved'+op.title()+'Req'] = record[op.title()+'Requirement']
            record.update(state['after'])
        return httpx.Response(200, json={**record,'Hidden':'private'})
    monkeypatch.setattr(s.net, 'client', lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    return state


def test_authenticated_preflight_and_single_submission(monkeypatch, mes):
    with review.prev.session() as (_,invoke):
        for g, op in ROUTES:
            args = configure(monkeypatch,g,op)
            create = op=='create'
            mes.update(writes=[], exists=not create)
            preflight = {k:v for k,v in args.items() if k!='entity'}
            info = json.loads(invoke('get_catalog_contract',dict(entity=g,operation=op,preflight=preflight)))
            assert info['preflight']['status']=='checks_passed' and not mes['writes']
            result = json.loads(invoke(op+'_catalog_item',args))
            assert result['submission_state']=='acknowledged' and result['instance_id']==ID
            assert 'private' not in str((result,info)) and ALIAS not in str((result,info))
            assert len(mes['writes'])==1
            method,path,body = mes['writes'][0]
            assert method==('POST' if create else 'PUT')
            assert path=='/Modeling/api/'+g+('' if create else '/'+ID)
            if not create:
                assert body==dict(name=NAME,description='New')
            elif g==s.SUMMARY:
                assert body['summarySQL']=='SELECT [Label], [Quantity] FROM [dbo].[Samples]'
                assert all(body[k] is False for k in s.FLAGS)
            elif g==s.IMAGE:
                assert result['file_reference_verified'] and not result['file_content_verified']
                assert body['uploadFile'] is False and body['authenticationType']==20
            elif g==s.LOG:
                assert body['objectInstanceId']==REF and body['logObjectType']==0
            elif g==s.SIGN:
                assert all(body[k]==LINK for k in s.REFS) and not s.CLEAR.intersection(body)
            elif g==s.EXT:
                assert body['required'] is False


@pytest.mark.parametrize('g,op',ROUTES)
def test_invalid_binding_body_schema_and_no_bypass(monkeypatch,mes,g,op):
    args = configure(monkeypatch,g,op,name='other')
    assert call(op,args)['stage']=='profile'
    configure(monkeypatch,g,op)
    for change in [dict(special_profile=None),dict(connection_profile='TEST'),dict(password_secret='SECRET'),
                   dict(fields={**args['fields'],'required':True}),dict(fields={**args['fields'],'summarySQL':'private'})]:
        result = call(op,{**args,**change})
        assert result['submission_state']=='not_submitted' and 'private' not in str(result)
    mes['schemas'][g]['required'].append('extra')
    assert call(op,args)['stage']=='contract'
    assert not mes['gets'] and not mes['writes']


@pytest.mark.parametrize('g,op',ROUTES)
def test_unknown_no_retry(monkeypatch,mes,g,op):
    args = configure(monkeypatch,g,op)
    mes.update(exists=op=='update')
    for timeout,reply in [(True,{}),(False,{'error':'private'}),(False,{'success':True})]:
        mes.update(writes=[],timeout=timeout,reply=reply,after={'Description':'private'})
        result = call(op,args)
        assert result['submission_state']=='unknown' and result['readback_required']
        assert 'private' not in str(result) and len(mes['writes'])==1


@pytest.mark.parametrize('g,change',[(s.EXT,{'Required':True}), (s.GROUP,{'DomainName':'private'}),
                                      (s.SIGN,{'ResolvedUpdateReq':LINK}), (s.LOG,{'ObjectInstanceId':REF})])
def test_guard_updates(monkeypatch,mes,g,change):
    args = configure(monkeypatch,g,'update')
    mes.update(exists=True, before={'InstanceLocked':True})
    assert call('update',args)['stage']=='target' and not mes['writes']
    mes.update(before={},after=change)
    assert call('update',args)['submission_state']=='unknown'


@pytest.mark.parametrize('g,change',[(s.IMAGE,{'identifier':'http://private.invalid/'}),
                                      (s.SUMMARY,{'columns':['A; DROP']}),(s.SUMMARY,{'targetTableName':'Samples'}),
                                      (s.SUMMARY,{'columns':['A','a']}),(s.LOG,{}),(s.SIGN,{})])
def test_invalid_settings_or_reference(monkeypatch,mes,g,change):
    args = configure(monkeypatch,g,'create', settings={**PROFILES[g],**change})
    mes.update(ref=ID)
    assert call('create',args)['stage']=='settings' and not mes['writes']


@pytest.mark.parametrize('g', ['SetSessionFilterTags','SPCControls'])
def test_blockers(mes,g):
    for op in ('create','update'):
        info = json.loads(asyncio.run(c.get_catalog_contract(g,op)))
        assert info['write_enabled'] is False and info['blocker']
        if g=='SetSessionFilterTags':
            assert info['required_readonly']==['name']
        args = dict(entity=g,fields={'name':NAME})
        if op=='update':
            args.update(expected_name=NAME,instance_id=ID)
        assert call(op,args)['submission_state']=='not_submitted'
    assert not mes['writes']
