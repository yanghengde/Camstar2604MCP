import asyncio
import json
import hashlib
import re
from unittest.mock import AsyncMock

import pytest
import httpx

from core.tool_catalog import TOOL_POLICIES
from tests.test_document_files import env
from tools import catalog_restricted_reads as r, catalog_modeling as c, document_files as d, quality
from scripts import validate_modeling_p5_29 as review

ID = '0000000000000001'
ROW = dict(InstanceID=ID,Name='N',Secret='hidden')
DIGEST = hashlib.sha256(b'hello').hexdigest()


def run(coro):
    return json.loads(asyncio.run(coro))


def test_registry():
    from agent.llm_client import register_tools
    rows, report = review.reconcile(review.prior.audit.Mapper(asyncio.run(register_tools())))
    assert (len(rows),report['covered'],report['remaining']) == (14,3679,157)
    policy = TOOL_POLICIES['stage_modeling_file']
    assert not policy.default_visible and policy.always_confirm


async def contract(group, method, path):
    params = [{'name':k, 'in':'path', 'required':True,'schema':dict(type='string')}
              for k in re.findall(r'{(\w+)}',path)]
    op = dict(parameters=params,responses={'200':{}})
    ref = {'$ref':r.PREFIX+'SPCControlEntity'}
    if method=='GET':
        schema = ref if params else dict(type='array',items=ref)
        op['responses']['200']['content'] = {'application/json':dict(schema=schema)}
        return op, {}
    if group in ('Upload','CreateDocuments'):
        field = 'files' if group=='Upload' else 'Documents'
        prop = dict(type='array',items=dict(type='string',format='binary'))
        schema = dict(type='object',properties={field:prop})
        op['requestBody'] = dict(content={'multipart/form-data':dict(schema=schema)})
        return op, {}
    params.append({'name':'selectionValuesExpression','in':'query','schema':dict(type='string')})
    model = {'SPCControls':'SPCControlEntity','RolePermissionses':'RolePermissionsEntity'}.get(group,group)
    op['requestBody'] = dict(content={'application/json':dict(schema={'$ref':r.PREFIX+model})})
    ref = {'$ref':r.PREFIX+'NamedObjectRef'}
    number = dict(type='integer',format='int32')
    props = dict(name=dict(type='string'),objectToChange=ref,factory=ref,maintenanceLevel=number,permissionType=number)
    return op, {model:dict(type='object',required=list(r.scope(group)['selection_scope']['fields']),properties=props)}


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setattr(r.native,'read_operation_contract',contract)
    request = AsyncMock()
    monkeypatch.setattr(r.native,'request',request)
    monkeypatch.setattr(r.security.ReadContext,'get',AsyncMock(return_value=ROW))
    return request


@pytest.mark.parametrize('group',sorted(r.GROUPS))
def test_form_projection(post,group):
    expr = r.scope(group)['allowed_expressions'][0]
    fields = {} if group in r.security.V4 else dict(name='N')
    if group == r.security.PERMISSIONS:
        fields = dict(objectToChange=dict(name='N',instanceId=ID),permissionType=1)
    post.return_value = json.dumps({expr:dict(SelectionValuesEx=[dict(ROW,Value=1)],RecordCount=1,RowCount=1)})
    result = run(c.request_catalog_selection_values(group,expr,fields,group not in r.ORDINARY))
    assert expr in result and 'hidden' not in str(result)
    assert post.await_args.args == ('POST','/api/'+group+'/RequestSelectionValues')
    assert post.await_args.kwargs['body'] == fields
    assert post.await_args.kwargs['params'] == dict(selectionValuesExpression=expr)


def test_denied_and_bad_forms(post):
    r.security.ReadContext.get.side_effect = ValueError('{"ErrorCode":13369354}')
    fields = dict(objectToChange=dict(name='N',instanceId=ID),permissionType=1)
    result = run(c.request_catalog_selection_values(r.security.PERMISSIONS,'PermissionType',fields,True))
    assert result['error_code']=='permission_denied'
    for g, expr, data, native in [('SPCControls','ObjectToChange',{},False),
            ('V4_Security','Factory',{'password':'hidden'},True),('V4_Security','ObjectChanges',{},True)]:
        asyncio.run(c.request_catalog_selection_values(g,expr,data,native))
    post.assert_not_awaited()


def test_enum_and_factory(post):
    post.return_value = json.dumps(dict(Factory=dict(SelectionValuesEx=[ROW],RowCount=1,RecordCount=1)))
    result = run(c.request_catalog_selection_values('V4_Security','Factory',{},True))
    assert result['Factory']['SelectionValuesEx']==[dict(Name='N',InstanceId=ID)]
    for raw in ['{"ErrorCode":13369354}', '{"MaintenanceLevel":{}, "maintenanceLevel":{}}',
                json.dumps(dict(MaintenanceLevel=dict(SelectionValuesEx=[dict(Name='N',Value=4)],RowCount=1,RecordCount=1)))]:
        post.return_value = raw
        assert not run(c.request_catalog_selection_values('V4_Security','MaintenanceLevel',{},True))['complete']


def test_native_spc(post):
    post.return_value = json.dumps(dict(value=[ROW,dict(ROW,InstanceID='2'*16)]))
    result = run(quality.list_quality_references('spc_control',limit=1,native_query=True))
    assert result['next_offset']==1 and result['rows']==[dict(Name='N',InstanceID=ID)]
    post.return_value = json.dumps(ROW)
    assert run(quality.get_quality_reference_details('spc_control',instance_id=ID,native_query=True))['complete']
    assert post.await_args.args == ('GET','/api/SPCControls/'+ID)
    assert not run(quality.get_quality_reference_details('spc_control',instance_id='2'*16,native_query=True))['complete']
    post.return_value = '0'
    assert run(c.count_catalog_items('SPCControls',native_query=True))['count']==0
    post.return_value = 'HTTP 400 {"ErrorCode":2424886,"Details":[{"ErrorCode":"2424886"}]}'
    err = run(c.count_catalog_items('SPCControls',native_query=True))
    assert err['mes_error_code']=='2424886' and 'count' not in err


@pytest.fixture
def files(env,monkeypatch):
    resolve,root = env
    resolve.return_value.update(IsRevOfRcd=True)
    monkeypatch.setattr(d,'UPLOAD_DB',root/'journal.sqlite')
    monkeypatch.setenv('CAMSTAR_DOCUMENT_SERVICE','TestSvc')
    monkeypatch.delenv('CAMSTAR_ALLOW_FILE_STAGING',raising=False)
    monkeypatch.setattr(d,'read_operation_contract',contract)
    monkeypatch.setattr(d,'document_name_matches',AsyncMock(return_value=[]))
    calls = []
    def handler(request):
        calls.append(request)
        if request.method=='POST':
            return httpx.Response(200,json=dict(path='hidden'))
        return httpx.Response(200,content=b'hello',headers={'Content-Disposition':'attachment'})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(d,'get_client',lambda:client)
    return calls


def test_by_name(files,env):
    args = dict(document_name='Doc.txt',use_ror=True,service_name='TestSvc')
    assert not run(d.download_document_file(**args))['complete']
    assert not files
    assert not run(d.download_document_file(**args,expected_sha256='0'*64))['complete']
    assert not list(d.DOWNLOAD_DIR.iterdir())
    assert run(d.download_document_file(**args,expected_sha256=DIGEST))['ror_verified']
    assert all(q.url.path=='/Modeling/api/Download/Service/TestSvc/Doc.txt' for q in files)


def test_service_create(files,env):
    for name in ('Other','../TestSvc',''):
        assert run(d.create_document_with_file('Doc.txt','aGVsbG8=',name))['submission_state']=='not_submitted'
    d.document_name_matches.side_effect = [[],[env[0].return_value]]
    result = run(d.create_document_with_file('Doc.txt','aGVsbG8=','TestSvc'))
    assert result['verified'] and 'hidden' not in str(result)
    assert [q.url.path for q in files]==['/Modeling/api/CreateDocuments/Service/TestSvc',
                                        '/Modeling/api/Download/Service/TestSvc/Doc.txt/1']
    assert b'name="Documents"' in files[0].content
    assert not run(d.verify_document_upload('Doc.txt'))['verified']
    assert not run(d.create_document_with_file('Doc.txt','aGVsbG8='))['verified']
    assert len(files)==2


def test_stage(files,monkeypatch):
    assert run(d.stage_modeling_file('Doc.txt','aGVsbG8='))['submission_state']=='not_submitted'
    monkeypatch.setenv('CAMSTAR_ALLOW_FILE_STAGING','1')
    result = run(d.stage_modeling_file('Doc.txt','aGVsbG8='))
    assert result['submission_state']=='unknown' and not result['storage_verified'] and 'hidden' not in str(result)
    assert files[0].url.path=='/Modeling/api/Upload' and b'name="files"' in files[0].content
    assert not run(d.verify_document_upload('Doc.txt'))['verified']
    assert run(d.create_document_with_file('doc.csv','aGVsbG8=','TestSvc'))['submission_state']=='not_submitted'
    assert run(d.stage_modeling_file('Doc.txt','aGVsbG8='))['submission_state']=='not_submitted'
    assert len(files)==1
