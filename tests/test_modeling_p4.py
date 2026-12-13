import asyncio
from collections import Counter
import json
import sqlite3
from unittest.mock import AsyncMock

import httpx
import pytest

from agent.tool_routing import select_tools
from scripts import validate_modeling_p4 as p4
from tools import document_files as docs


@pytest.fixture
def probe(monkeypatch, tmp_path):
    db = tmp_path / 'uploads.sqlite3'
    monkeypatch.setattr(docs, 'UPLOAD_DB', db)
    monkeypatch.setattr(docs, 'get_client', lambda: pytest.fail('unexpected file transfer'))
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(docs, 'document_name_matches', lookup)

    async def contract(group, method, path):
        op = {'responses': {'200': {}}}
        if group == 'Download':
            assert method == 'GET'
            op['parameters'] = [{'name': x, 'required': True, 'in': 'path'} for x in ('documentName', 'revision')]
        else:
            assert method == 'POST' and path == '/api/' + group
            field = {'Upload': 'files', 'CreateDocuments': 'Documents'}[group]
            binary = {'type': 'array', 'items': {'type': 'string', 'format': 'binary'}}
            schema = {'type': 'object', 'properties': {field: binary}}
            op['requestBody'] = {'content': {'multipart/form-data': {'schema': schema}}}
        return op, {}

    swagger = AsyncMock(side_effect=contract)
    monkeypatch.setattr(docs, 'read_operation_contract', swagger)
    return db, lookup, swagger


def preflight(name='P4-check.txt'):
    return json.loads(asyncio.run(docs.verify_document_upload(name, 'preflight')))


def test_contract_only_never_posts_or_creates_journal(probe):
    db, lookup, swagger = probe
    result = preflight()
    assert result['state'] == 'no_conflicts_detected' and result['complete']
    assert result['submission_state'] == 'not_submitted'
    assert not result['server_storage_verified'] and not result['write_permission_verified']
    assert result['contracts']['Upload']['operation'] == 'contract_only'
    assert result['contracts']['CreateDocuments']['multipart_field'] == 'Documents'
    assert swagger.await_count == 3 and not db.exists()
    lookup.assert_awaited_once_with(('P4-check.txt', 'P4-check'))


def test_conflicts_block_either_alias(probe):
    db, lookup, _ = probe
    lookup.return_value = [{'Name': 'P4-check', 'Notes': 'private'}]
    result = preflight()
    assert result['state'] == 'blocked' and result['name_exists'] and 'private' not in str(result)
    lookup.return_value = []
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE submitted(environment TEXT,name TEXT,sha256 TEXT)')
        con.execute('INSERT INTO submitted VALUES(?,?,?)', (docs.CAMSTAR_BASE_URL.rstrip('/'), 'p4-check', 'secret'))
    result = preflight()
    assert result['state'] == 'blocked' and result['prior_submission'] and 'secret' not in str(result)


def test_unknown_contract_and_name_errors_are_redacted(probe):
    _, lookup, swagger = probe
    assert preflight('../P4.txt')['failed_stage'] == 'filename'
    swagger.assert_not_awaited()
    lookup.side_effect = ValueError('private')
    result = preflight()
    assert not result['complete'] and result['failed_stage'] == 'Documents' and 'private' not in str(result)
    swagger.side_effect = None
    swagger.return_value = ({'responses': {'200': {}}}, {})
    result = preflight()
    assert result['state'] == 'unknown' and result['failed_stage'] == 'Upload'


def test_diagnostic_does_not_echo_server_text():
    response = httpx.Response(400, json={'errorCode': 2424886, 'message': 'private'},
                              headers={'X-Request-ID': 'a' * 32, 'Set-Cookie': 'private'})
    info = docs.upload_diagnostic(response)
    assert info['request_id'] == 'a' * 32 and info['mes_error_code'] == '2424886'
    assert len(info['response_sha256']) == 64 and 'private' not in str(info)
    invalid = httpx.Response(400, text='private', headers={'X-Request-ID': 'private'})
    assert set(docs.upload_diagnostic(invalid)) == {'http_status', 'response_sha256'}


def test_readiness_routing():
    tools = [{'function': {'name': n}} for n in ('verify_document_upload', 'create_document_with_file')]
    chosen = select_tools(tools, [{'role': 'user', 'content': '文件上传预查'}])
    assert [t['function']['name'] for t in chosen] == ['verify_document_upload']


def test_recheck_scope_and_review():
    rows = p4.audit.load_rows('modeling-p4-recheck.csv')
    assert Counter(r['范围'] for r in rows) == {'查询': 200, '写入契约': 59, '限制': 179}
    assert len({(r['分组'], r['归一化操作']) for r in rows}) == len(rows)
    assert {r['分组'] for r in rows if r['本次复查'] == '取样失败'} == {
        r['实体'] for r in p4.audit.load_rows('modeling-p4-identity.csv')}
    assert {(r['分组'], r['归一化操作']) for r in rows if r['范围'] == '限制'} == {
        (r['分组'], r['归一化操作']) for r in p4.audit.load_rows('modeling-p3-review.csv') if r['判定'] == '受限'}
