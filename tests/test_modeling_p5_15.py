"""Authenticated MCP and simulated MES writes for SPC and image metadata."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_15 as review
from tools import catalog_changes as changes, catalog_modeling as c, catalog_image_revision as image

ID = '1' * 16
ARGS = dict(instance_id=ID, expected_name='Example', fields={'notes': 'updated'})
IMAGE = dict(**ARGS, expected_revision='A')


def row(g, **values):
    base = dict.fromkeys(c.catalog_reads.fields(g, True))
    base.update(InstanceID=ID, Name='Example', IsFrozen=False, InstanceLocked=False, Notes='old')
    if g == image.ENTITY:
        base.update(Revision='A', IsRevOfRcd=True, Description='same', AuthenticationType=20,
                    IsAttachment=False, UploadFile=False, XShareURN=None, Status=1,
                    Identifier='private', FileName='private', FileLocation='private', FileVersion='1')
    return {**base, **values}


def image_reads(**values):
    r = row(image.ENTITY, **values)
    return [r, {'value': [r]}, r]


@pytest.fixture
def io(monkeypatch):
    schemas = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))
    async def contract(g, method, path):
        schema = schemas['contracts'][g]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, {}
    get = AsyncMock()
    submit = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(c.native, 'read_operation_contract', contract)
    monkeypatch.setattr(c.ReadContext, 'get', get)
    for module in (c, image):
        monkeypatch.setattr(module, 'request', submit)
    return get, submit, schemas['contracts']


def update(g, **overrides):
    args = IMAGE if g == image.ENTITY else ARGS
    return json.loads(asyncio.run(c.update_catalog_item(g, **{**args, **overrides})))


def test_mcp_contract_preflight_and_submit(io):
    get, submit, _ = io
    with review.prev.session() as (_, invoke):
        for g in sorted(changes.SPC | {image.ENTITY}):
            for action in (['update'] if g == image.ENTITY else ['create', 'update']):
                create = action == 'create'
                args = IMAGE if g == image.ENTITY else ARGS
                if create:
                    args = {'fields': dict(name='Example', notes='updated')}
                before = (image_reads() if g == image.ENTITY else [{'value': []}] if create else [row(g)])
                after = row(g, Notes='updated')
                get.side_effect = before
                info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action,
                                          preflight=args['fields'] if create else args)))
                assert info['preflight']['status'] == 'checks_passed' and 'private' not in str(info)
                submit.assert_not_awaited()
                get.side_effect = before + (image_reads(Notes='updated') if g == image.ENTITY else
                                            [{'value': [after]}, after] if create else [after])
                out = json.loads(invoke(action + '_catalog_item', dict(entity=g, **args)))
                assert out['submission_state'] == 'acknowledged' and out['field_checks']['Notes']
                assert 'private' not in str(out)
                if g == image.ENTITY:
                    assert out['file_reference_verified'] and not out['file_content_verified']
                expected = {**args['fields'], 'name': 'Example'}
                if g == image.ENTITY:
                    expected['revision'] = 'A'
                submit.assert_awaited_once_with('POST' if create else 'PUT',
                    '/api/' + g + ('' if create else '/' + ID), body=expected, response_formatter=c.raw_json)
                submit.reset_mock()


@pytest.mark.parametrize('g', sorted(changes.SPC))
def test_spc_duplicate_and_isolation(io, g):
    get, submit, _ = io
    get.return_value = {'value': [row(g)]}
    for name in ['Example', 'cdx-c6-model-demo']:
        result = json.loads(asyncio.run(c.create_catalog_item(g, {'name': name})))
        assert result['submission_state'] == 'not_submitted'
    get.return_value = row(g, Name='CDX-C6-MODEL-DEMO')
    assert update(g, expected_name=get.return_value['Name'])['submission_state'] == 'not_submitted'
    submit.assert_not_awaited()


@pytest.mark.parametrize('g', sorted(changes.SPC | {image.ENTITY}))
@pytest.mark.parametrize('change', [dict(InstanceLocked=True), dict(IsFrozen=True), dict(Name='other')])
def test_protection(io, g, change):
    get, submit, _ = io
    get.return_value = row(g, **change)
    assert update(g)['submission_state'] == 'not_submitted'
    submit.assert_not_awaited()


@pytest.mark.parametrize('g', sorted(changes.SPC | {image.ENTITY}))
def test_reject_extra_fields_and_schema_drift(io, g):
    _, submit, schemas = io
    for key in ['name', 'revision', 'identifier', 'entries', 'spcViolationParams', 'uploadFile']:
        schemas[g]['properties'][key] = {'type': 'string'}
        assert update(g, fields={key: 'x'})['submission_state'] == 'not_submitted'
    schemas[g]['required'].append('extra')
    assert update(g)['submission_state'] == 'not_submitted'
    submit.assert_not_awaited()


@pytest.mark.parametrize('g', sorted(changes.SPC | {image.ENTITY}))
@pytest.mark.parametrize('reply', ['{}', '{"ok":0}', '{"success":false}', TimeoutError(), '{"success":true}'])
def test_unknown_never_retries(io, g, reply):
    get, submit, _ = io
    get.side_effect = image_reads() + image_reads(Notes='updated', FileName='changed') if g == image.ENTITY else [row(g)]*2
    submit.side_effect = [reply]
    out = update(g)
    assert out['submission_state'] == 'unknown' and out['readback_required'] and 'private' not in str(out)
    submit.assert_awaited_once()


@pytest.mark.parametrize('change', [dict(UploadFile=True), dict(Revision='B'), dict(IsRevOfRcd=False),
                                     dict(IsAttachment=True), dict(XShareURN='private'), dict(AuthenticationType=1)])
def test_image_requires_matching_current_external(io, change):
    get, submit, _ = io
    get.return_value = row(image.ENTITY, **change)
    assert update(image.ENTITY)['submission_state'] == 'not_submitted'
    assert update(image.ENTITY, expected_revision=None)['submission_state'] == 'not_submitted'
    submit.assert_not_awaited()
