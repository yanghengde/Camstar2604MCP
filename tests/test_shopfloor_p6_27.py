import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.test_shopfloor_p6_4 import env, run, c, aux, p, CID, MID, HID, TX, station, verify
from tests.test_shopfloor_p6_19 import (flow,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OWNER,TASK,result,execute,plans,x,echo)
from tools import activity_attachments as aa

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-27-contract.json').read_bytes())


async def schema(service):
    return DOC[service][service],DOC[service]


@pytest.fixture
def container(env,monkeypatch):
    env.update(note='old',share=dict(DocumentId=HID,DocumentRevision='1',Status=1,IsFrozen=False,
        XShareURN='urn:demo',XShareContainerId='1'*32,XShareCollabspaceId='2'*32,XShareContainerName='Folder',
        XShareContainerType='Project',XShareParentFolder='/'))
    env['echo'].update(ESigDetails=[],EmailGroup=None,DataCollectionDef=None,IsDetached=False)
    old=p.query_rows

    async def sql(query):
        if 'FROM Container WHERE ContainerId' in query:
            return [dict(ContainerComments='new' if env['calls'] else env['note'],ChangeCount=env['row']['ChangeCount'])]
        if 'FROM ContainerMaintHistory' in query:
            return [dict(ContainerMaintHistoryId=HID,ChildProcessingMode=0,TxnId=TX,IsPreHistory=pre,
                         ContainerComments=note) for pre,note in [(True,env['note']),(False,env.get('after','new'))]]
        if 'FROM Document WHERE' in query:
            return [env['share']]
        if 'FROM AttachDocumentHistory' in query:
            return [dict(AttachDocumentHistoryId=HID,HistoryMainlineId=MID,TxnId=TX,ObjectInstanceId=CID,
                AttachedDocumentId=HID,DocumentName='Spec',DocumentRevision='1',AttachmentType=3,IsDetached=False,
                UseROR=False,Comments=env['history'][0]['Comments'])]
        return await old(query)

    async def attachments(*args):
        return [dict(document_id=HID,name='Spec',revision='1',use_ror=False)] if env['calls'] or env.get('duplicate') else []

    monkeypatch.setattr(p,'query_rows',sql)
    monkeypatch.setattr(p,'container_state',AsyncMock(return_value=(dict(Status=1),CID)))
    monkeypatch.setattr(aux,'persistent_state',c.persistent_state)
    monkeypatch.setattr(aux,'current_attachments',attachments)
    monkeypatch.setattr(aux,'named_reference',AsyncMock(return_value=(
        dict(name='Spec',revision='1',instanceId=HID,useROR=False),dict(Status=1,IsFrozen=False,ChangeCount=1))))
    for mod in (aux,c):
        monkeypatch.setattr(mod,'native_contract',schema)
    return env


def prepare(action,**extra):
    args = dict(expected_value='old',new_value='new') if action=='update_comments' else dict(
        document_name='Spec',document_revision='1',xshare_urn='urn:demo')
    return run(aux.prepare_container_auxiliary_action(action,'Old',CID,**(args|extra)))


@pytest.mark.parametrize('action,service',[('update_comments','ContainerMaint'),('attach_xshare','XShareAttachDocument')])
def test_container(container,action,service):
    ready=prepare(action)
    assert ready.get('state')=='ready',ready
    body=ready['request']
    if action=='update_comments':
        assert body['childProcessingMode']==0 and body['serviceDetail']==dict(containerComments='new')
    else:
        assert body['attachmentType']==3 and body['xShareURN']=='urn:demo' and not body['attachAsROR']
    ids=ready['plan_id'],ready['plan_digest']
    if action=='update_comments':
        summary=p.confirmation_summary(*ids)
        assert 'old' in summary and 'new' in summary
    run(station.execute_production_station_transition(*ids))
    report=run(verify.verify_production_transaction(*ids))
    assert report['transaction_verified'],report
    run(station.execute_production_station_transition(*ids))
    assert container['calls']==[service]


@pytest.mark.parametrize('action',['update_comments','attach_xshare'])
def test_drift(container,action):
    ready=prepare(action)
    container['note']='changed'
    container['share']['XShareContainerId']='3'*32
    run(station.execute_production_station_transition(ready['plan_id'],ready['plan_digest']))
    assert not container['calls']


def test_wrong_inputs(container):
    assert 'error' in prepare('update_comments',expected_value='wrong')
    assert 'error' in prepare('update_comments',new_value='old')
    assert 'error' in prepare('update_comments',xshare_urn='other')
    assert 'error' in prepare('attach_xshare',xshare_urn='urn:other')
    container['duplicate']=True
    assert 'error' in prepare('attach_xshare')
    container['echo']['ESigRequirement']={'Name':'required'}
    assert 'error' in prepare('update_comments')


@pytest.fixture
def docs(flow,monkeypatch):
    s=flow
    s.update(stage=45,changes=dict(AttachmentsId=MID),reply={},doc={})
    old=x.q.sql_rows

    async def sql(query,limit):
        if 'FROM DocAttachments a ' in query:
            return [dict(DocAttachmentsId=MID,ParentId=TASK,SetVersion=1,SetType=7532,SetFrozen=False,
                AttachedDocId=HID,DocumentName='Report',Description='old',Version='1',DocContentsId=42,
                ChangeCount=1,IsFrozen=False,CDOTypeId=7535)|s['doc']]
        if 'FROM DocAttachmentsHistory' in query:
            return []
        return await old(query,limit)

    async def load(method,path,**kw):
        assert path.endswith('/DocAttachmentsTxn/PerformEvent')
        assert kw['body']['event']==dict(eventName='Load')
        return json.dumps(dict(echo(kw['body']['inputData']),Employee={'InstanceId':OWNER},
            User={'InstanceId':OWNER},AttachmentsOwner={'InstanceId':TASK},ProcessESignatures=True,
            ESigRequirement=None,AdditionalESigReqs=[],ESigDetails=[],EmailGroup=None,DataCollectionDef=None)|s['reply'])

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(aa,'request',load)
    monkeypatch.setattr(x,'native_contract',schema)
    return s


def change(**kw):
    args=dict(attachment_id=HID,expected_description='old',new_description='new')
    return result(x.prepare_quality_process_object('update_attachment','E',EVENT,'Org',TASK,'Activity',45,
                  'Reviewed',**(args|kw)))


def test_document(docs):
    ready=change()
    assert 'error' not in ready,ready
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(service,body)]=docs['posts']
    assert service=='DocAttachmentsTxn'
    assert body['docDetail']==dict(action=3,attachedDocRef=dict(instanceId=HID,name='Report'),
        name='Report',description='new',version='1',docContentsId=42)
    check=result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert check['history_candidates']==[] and not check['retry_allowed']


@pytest.mark.parametrize('patch',[dict(doc=dict(ParentId=TX)),dict(doc=dict(IsFrozen=True)),
    dict(doc=dict(Description='other')),dict(reply=dict(AttachmentsOwner=dict(InstanceId=TX))),
    dict(reply=dict(User=dict(InstanceId=TX)))])
def test_doc_guard(docs,patch):
    docs.update(patch)
    assert 'error' in change()
    assert not docs['posts']


def test_content_drift(docs):
    ready=change()
    docs['doc']=dict(DocContentsId=43)
    execute(ready)
    assert not docs['posts']


def test_wrong_comment_history(container):
    ready=prepare('update_comments')
    ids=ready['plan_id'],ready['plan_digest']
    run(station.execute_production_station_transition(*ids))
    container['after']='different'
    assert not run(verify.verify_production_transaction(*ids))['transaction_verified']


def test_routing():
    import asyncio
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    tools=asyncio.run(register_tools())
    for prompt,name in [('修改容器备注','prepare_container_auxiliary_action'),
                        ('XShare挂接文档','prepare_container_auxiliary_action'),
                        ('修改质量活动附件说明','prepare_quality_process_object')]:
        selected=select_tools(tools,[dict(role='user',content=prompt)])
        assert name in {t['function']['name'] for t in selected}


@pytest.mark.parametrize('mode', ['ok','wrong_id','oversize','redirect','html','session','truncated'])
def test_download_attachment(docs, monkeypatch, mode):
    import base64
    import hashlib
    import httpx
    from contextlib import nullcontext
    from unittest.mock import MagicMock
    from tools.shopfloor_events import INDEX

    group = 'DocAttachmentsTxn'
    path = '/api/DocAttachmentsTxn/Download'
    op = {'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/' + group}}}}}
    schema = dict(paths={path:{'post':op}}, components=dict(schemas=DOC[group]))
    client = MagicMock()
    response = httpx.Response(200, json=schema)
    monkeypatch.setitem(INDEX[group], 'sha256', hashlib.sha256(response.content).hexdigest())
    client.get = AsyncMock(return_value=response)
    monkeypatch.setattr(x, 'verified_channel', lambda: nullcontext(client))
    content = b'%PDF-1.4 sample'
    headers = {'Content-Disposition':'attachment; filename="Report.pdf"', 'Content-Type':'application/pdf'}
    if mode == 'oversize':
        content += b'x' * aa.MAX_DOWNLOAD
    if mode == 'html':
        content = b'<html>sign in</html>'
    if mode == 'session':
        headers['Set-Cookie'] = 'sid=test'
    if mode == 'truncated':
        headers['Content-Length'] = '200'
    client.stream.return_value.__aenter__.return_value = httpx.Response(
        302 if mode=='redirect' else 200, headers=headers, content=content)
    out = result(x.get_quality_process_object_context('update_attachment','E',EVENT,'Org',TASK,
                                                      download_attachment_id=TX if mode=='wrong_id' else HID))
    if mode=='ok':
        assert base64.b64decode(out['download']['content_base64']) == content
        assert client.stream.call_args.kwargs['json'] == {
            'attachments':{'instanceId':MID}, 'docDetail':dict(action=0,name='Report',version='1')}
    else:
        assert 'error' in out and 'download' not in out
    assert client.stream.call_count == int(mode != 'wrong_id')
    assert not docs['posts']
