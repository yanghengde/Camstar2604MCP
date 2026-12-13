import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_14 as review
from tools import catalog_modeling as catalog, catalog_deletion as deletion, catalog_image_revision as image
from tools import catalog_reads

ID, NEW = '1' * 16, '2' * 16
NAME = "Image'A"
BASE = dict(entity='isImages', name=NAME, instance_id=ID, expected_revision='A',
            revision='B', action='create_revision', fields={'description':'new'})
OPTIONS = dict(name=NAME, instance_id=ID, revision='A', new_revision='B', fields=BASE['fields'])


def row(new=False):
    return dict(InstanceID=NEW if new else ID, Name=NAME, Revision='B' if new else 'A', IsRevOfRcd=not new,
                IsFrozen=False, InstanceLocked=False, Description='new' if new else 'old', Notes='original',
                Identifier='https://example.invalid/private', FileName='private.png', FileVersion='1',
                FileLocation='private', AuthenticationType=20, IsAttachment=False, UploadFile=False,
                XShareURN=None, Status=1)


def reads():
    return [row(), {'value': []}, {'value': [row()]}, row(),
            {'value': [row(True)]}, row(True), {'value': [row()]}, row()]


def revise(**options):
    return json.loads(asyncio.run(catalog.revise_catalog_item(**{**BASE, **options})))


@pytest.fixture
def io(monkeypatch):
    schema = {'required':['name','revision'], 'type':'object',
              'properties':{k:{'type':'boolean' if k=='isRevOfRcd' else 'string'}
                            for k in ('name','revision','isRevOfRcd','description','notes')}}
    async def contract(g, method, path):
        if method == 'DELETE' and g in deletion.RELATED:
            return {'parameters':[dict(name='key', required=True, schema={'type':'string'}, **{'in':'path'})],
                    'responses':{'200':{}}}, {}
        assert (g, method, path) == ('isImages','PATCH',image.PATH)
        return {'responses':{'200':{}}, 'requestBody':{'content':{'application/json':{'schema':schema}}}}, {}
    get = AsyncMock()
    submit = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    monkeypatch.setattr(image.ReadContext, 'get', get)
    monkeypatch.setattr(image, 'request', submit)
    monkeypatch.setattr(deletion, 'request', submit)
    monkeypatch.setattr(deletion, 'query_rows', AsyncMock(side_effect=AssertionError('unexpected SQL')))
    return get, submit, schema


def test_authenticated_tools_with_mock_mes(io, monkeypatch):
    get, submit, _ = io
    with review.prev.session() as (_, invoke):
        get.side_effect = reads()[:4]
        report = json.loads(invoke('get_catalog_contract', dict(entity='isImages',operation='revise',preflight=OPTIONS)))
        assert report['preflight']['status'] == 'checks_passed' and 'private' not in str(report)
        submit.assert_not_awaited()
        get.side_effect = reads()
        out = json.loads(invoke('revise_catalog_item', BASE))
        assert out['revision_verified'] and out['file_reference_verified'] and not out['file_content_verified']
        assert out['current_revision'] == 'A' and out['instance_id'] == NEW and 'private' not in str(out)
        submit.assert_awaited_once_with('PATCH',image.PATH,body=dict(name=NAME,revision='B',isRevOfRcd=False,
                                        description='new'),response_formatter=image.raw_json)
        for g in deletion.RELATED:
            submit.reset_mock()
            target = dict.fromkeys(catalog_reads.fields(g, True))
            target.update(InstanceID=ID, Name=NAME, IsFrozen=False, InstanceLocked=False)
            get.side_effect = [target, target, {'value':[]}]
            evidence = dict(TargetId=ID, TargetName=NAME, ChangeCount='1', IsFrozen='false',
                            **{f'N{i}':'0' for i in range(len(deletion.COMMON + deletion.LINKS[g]))})
            monkeypatch.setattr(deletion, 'query_rows', AsyncMock(return_value=[evidence]))
            submit.side_effect = ['{"success":true}', '❌ HTTP 404 Error\n']
            result = json.loads(invoke('delete_catalog_item', dict(entity=g, instance_id=ID, expected_name=NAME)))
            assert result['submission_state'] == 'acknowledged'
            assert [call.args for call in submit.await_args_list] == [(m, f'/api/{g}/{ID}') for m in ('DELETE','GET')]


@pytest.mark.parametrize('options', [
    {'fields':{}}, {'action':'set_current'}, {'revision':'a'}, {'instance_id':'0'*16},
    {'fields':{'fileName':'x'}}, {'fields':{'uploadFile':True}}, {'fields':{'identifier':'external'}},
    {'fields':{'isRevOfRcd':True}}, {'fields':{'notes':None}}])
def test_local_rejection(io, options):
    assert revise(**options)['submission_state'] == 'not_submitted'
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


@pytest.mark.parametrize('patch', [
    {'IsFrozen':True}, {'IsRevOfRcd':False}, {'InstanceLocked':None}, {'Name':'other'},
    {'InstanceID':NEW}, {'Revision':'B'}, {'AuthenticationType':10}, {'UploadFile':True},
    {'IsAttachment':True}, {'XShareURN':'private'}, {'Identifier':''}, {'@odata.nextLink':'private'}])
def test_unverified_source(io, patch):
    io[0].return_value = {**row(), **patch}
    out = revise()
    assert out['submission_state'] == 'not_submitted' and 'private' not in str(out)
    io[1].assert_not_awaited()


@pytest.mark.parametrize('position,patch', [
    (1,{'value':[row(True)]}), (1,{'@odata.nextLink':'hidden'}), (2,{'value':[]}),
    (2,{'value':[row(),row()]}), (3,{'Notes':'changed'}),
    (4,{'value':[]}), (4,{'value':[row(True),row(True)]}), (5,{'FileName':'changed'}),
    (5,{'Identifier':'private'}), (5,{'Description':'old'}), (5,{'IsRevOfRcd':True}),
    (5,{'Notes':'changed'}), (6,{'value':[row(True)]}), (7,{'Revision':'B'})])
def test_mismatch(io, position, patch):
    data = reads()
    data[position].update(patch)
    io[0].side_effect = data
    out = revise()
    assert out['submission_state'] == ('unknown' if position >= 4 else 'not_submitted')
    assert io[1].await_count == int(position >= 4)
    assert 'private' not in str(out)


@pytest.mark.parametrize('reply', [TimeoutError(), '{"error":"private"}', '{}', '{"ok":false}', '❌ HTTP 500 private'])
def test_unknown_without_retry(io, reply):
    io[0].side_effect = reads()
    io[1].side_effect = [reply]
    out = revise()
    assert out['submission_state'] == 'unknown' and out['readback_required'] and 'private' not in str(out)
    io[1].assert_awaited_once()


def test_drift(io):
    io[2]['required'].append('uploadFile')
    assert revise()['submission_state'] == 'not_submitted'
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


@pytest.mark.parametrize('g', sorted(deletion.RELATED))
def test_specific_reference_blocks(io, monkeypatch, g):
    target = dict.fromkeys(catalog_reads.fields(g, True))
    target.update(InstanceID=ID, Name=NAME, IsFrozen=False, InstanceLocked=False)
    io[0].return_value = target
    links = deletion.COMMON + deletion.LINKS[g]
    evidence = dict(TargetId=ID, TargetName=NAME, ChangeCount='1', IsFrozen='false',
                    **{f'N{i}':str(int(i==len(links)-1)) for i in range(len(links))})
    monkeypatch.setattr(deletion,'query_rows', AsyncMock(return_value=[evidence]))
    result = json.loads(asyncio.run(catalog.delete_catalog_item(g, ID, NAME)))
    assert result['submission_state'] == 'not_submitted' and result['blockers'] == [links[-1]]
    io[1].assert_not_awaited()
