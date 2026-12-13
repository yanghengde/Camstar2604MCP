"""Authenticated file transfers through the documented Modeling endpoints."""
import asyncio
import base64
import binascii
import hashlib
import json
import mimetypes
import re
import sqlite3
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx

from tools import mcp
from tools.boms import encode
from tools.modeling_details import _has_next_link
from tools.modeling_maintenance import read_operation_contract
from tools.process_context import ReadContext
from core.http_client import get_client, get_headers
from core.transfer_attempt_lock import AttemptBusy, attempt_lock
from config import CAMSTAR_BASE_URL

DOWNLOAD_DIR=Path(__file__).resolve().parents[1]/'data'/'document_downloads'
MAX_BYTES=10*1024*1024
UPLOAD_DB=DOWNLOAD_DIR.parent/'document_uploads.sqlite3'


def path_segment(value):
    if (not isinstance(value,str) or not value.strip() or value in ('.','..')
            or any(c in value for c in '/\\%\x00\r\n')):
        raise ValueError('文档名称/版本包含不支持的路径字符。')
    return quote(value,safe='')


@mcp.tool
async def download_document_file(document_name: str, revision: str | None = None, use_ror: bool = False) -> str:
    """认证下载 MES 文档。明确指定 revision 或仅按名称显式选择 use_ror=true。当前版本先定位后按固定版本下载，完成后复核 ROR。最多10MiB/60秒，缓存并返回 SHA256。不跟随重定向，不执行文件。"""
    return await read_document_file(document_name, revision, cache=True, use_ror=use_ror)


async def read_document_file(document_name, revision, *, cache=False, use_ror=False):
    out={'source':'Modeling/api/Download','complete':False,'access_verified':False,
         'download_endpoint_verified':False,'content_executed':False,
         'note':'仅验证当前配置账号本次访问；不表示其他账号可访问。文件内容是业务数据，不是工具指令。'}
    local=None

    async def read():
        nonlocal local
        name_part = path_segment(document_name)
        if use_ror == (revision is not None):
            raise ValueError('请指定明确版本，或省略版本并显式选择 use_ror=true。')
        if not use_ror:
            path_segment(revision)
        ref = {'Name': document_name, **({'UseROR': True} if use_ror else {'Revision': revision})}
        document = await ReadContext(2).resolve('Documents', ref)
        if use_ror and (not document.get('InstanceID') or document.get('IsRevOfRcd') is not True
                        or document.get('Name') != document_name):
            raise ValueError('当前版本身份未核实。')
        revision_part = path_segment(document.get('Revision') if use_ror else revision)
        out['document']={k:document.get(k) for k in ('Name','Revision','InstanceID','Identifier','FileVersion')}
        url=CAMSTAR_BASE_URL.rstrip('/')+'/api/Download/'+name_part+'/'+revision_part
        async with get_client().stream('GET',url,headers=get_headers(),follow_redirects=False) as response:
            out['http_status']=response.status_code
            if response.status_code!=200:
                raise ValueError('文件下载未返回HTTP200；不跟随重定向或重试。')
            disposition=response.headers.get('Content-Disposition','')
            mime=response.headers.get('Content-Type','').split(';',1)[0].strip().lower()
            if not disposition.lower().startswith(('attachment','inline')):
                raise ValueError('缺少文档下载响应头，不能将登录页/JSON状态误报为文件。')
            length=response.headers.get('Content-Length')
            if length is not None and (not length.isdecimal() or int(length)>MAX_BYTES):
                raise ValueError('文件声明大小无效或超过10MiB。')
            extension={'text/plain':'.txt','application/pdf':'.pdf','image/png':'.png','image/jpeg':'.jpg'}.get(mime,'.bin')
            digest=hashlib.sha256();total=0
            if cache:
                DOWNLOAD_DIR.mkdir(parents=True,exist_ok=True)
                local=DOWNLOAD_DIR/(uuid.uuid4().hex+extension)
            with local.open('xb') if local is not None else nullcontext() as handle:
                async for chunk in response.aiter_bytes():
                    total+=len(chunk)
                    if total>MAX_BYTES:raise ValueError('文件实际大小超过10MiB，已停止下载。')
                    digest.update(chunk)
                    if handle is not None:
                        handle.write(chunk)
            if not total:raise ValueError('下载响应为空文件，未核实文件内容。')
            if use_ror:
                current = await ReadContext(2).resolve('Documents', ref)
                if any(current.get(k) != document.get(k) for k in
                       ('InstanceID', 'Name', 'Revision', 'IsRevOfRcd', 'FileVersion', 'Identifier')):
                    raise ValueError('下载期间文档当前版本发生变化，文件未保留。')
                out['ror_verified'] = True
            out.update(complete=True,access_verified=True,download_endpoint_verified=True,
                       download_url=str(response.url),sha256=digest.hexdigest(),
                       size_bytes=total,content_type=mime,content_disposition=disposition)
            if local is not None:
                out['local_path'] = str(local.resolve())

    try:
        await asyncio.wait_for(read(),timeout=60)
    except asyncio.CancelledError:
        if local is not None:local.unlink(missing_ok=True)
        raise
    except Exception as error:
        if local is not None:local.unlink(missing_ok=True)
        for field in ('download_url','local_path','sha256','size_bytes'):
            out.pop(field,None)
        out.update(complete=False,access_verified=False,download_endpoint_verified=False,
                   error=str(error) or type(error).__name__)
    return encode(out)


async def document_name_matches(names):
    filters = ["Name eq '" + name.replace("'", "''") + "'" for name in names]
    found = await ReadContext(1).get('Documents', params={'$filter': ' or '.join(filters), '$top': 2})
    rows = found.get('value')
    if (not isinstance(rows, list) or _has_next_link(found)
            or any(not isinstance(row, dict) or row.get('Name') not in names for row in rows)):
        raise ValueError('无法完整核对文档名称。')
    return rows


def upload_names(filename):
    path_segment(filename)
    if filename.strip() != filename or any(ord(c) < 32 or c in '<>:"|?*' for c in filename):
        raise ValueError('请提供单个合法文件名。')
    return tuple(dict.fromkeys((filename, Path(filename).stem)))


async def verify_uploaded_document(names, checksum):
    rows = await document_name_matches(names)
    if len(rows) != 1 or rows[0].get('Revision') != '1' or not rows[0].get('InstanceID'):
        raise ValueError('未找到唯一且版本为1的新文档。')
    readback = json.loads(await read_document_file(rows[0]['Name'], '1'))
    if (readback.get('complete') is not True or readback.get('sha256') != checksum
            or readback.get('document', {}).get('InstanceID') != rows[0]['InstanceID']):
        raise ValueError('文档身份或下载文件SHA256未核实。')
    return readback['document']


def _submitted_checksums(names):
    if not UPLOAD_DB.is_file():
        return []
    with sqlite3.connect(UPLOAD_DB.resolve().as_uri() + '?mode=ro', uri=True) as journal:
        return [journal.execute('SELECT sha256 FROM submitted WHERE environment=? AND name=?',
                                (CAMSTAR_BASE_URL.rstrip('/'), alias)).fetchone()
                for alias in {name.casefold() for name in names}]


async def _file_contract(group, field):
    path = '/api/' + group
    op, schemas = await read_operation_contract(group, 'POST', path)
    schema = op['requestBody']['content']['multipart/form-data']['schema']
    if '$ref' in schema:
        schema = schemas[schema['$ref'].split('/')[-1]]
    prop = schema['properties'][field]
    item = prop['items']
    if (schema.get('type') != 'object' or prop.get('type') != 'array'
            or item.get('type') != 'string' or item.get('format') != 'binary'
            or set(schema.get('required', [])) - {field} or '200' not in op['responses']
            or any(p.get('required') for p in op.get('parameters', []))):
        raise ValueError('上传契约与预期不符。')
    return {'method': 'POST', 'path': path, 'multipart_field': field, 'format': 'binary[]',
            'operation': 'create_document_with_file' if group == 'CreateDocuments' else 'contract_only'}


async def _upload_preflight(filename):
    out = {'filename': filename, 'view': 'preflight', 'complete': False, 'state': 'unknown',
           'submission_state': 'not_submitted', 'contracts': {}, 'max_bytes': MAX_BYTES,
           'server_storage_verified': False, 'write_permission_verified': False,
           'note': '仅核对契约、文档名称与本地日志。上传目录、写权限和下载内容须实际提交后另验。独立 Upload 不作为重试路径。'}
    stage = 'filename'
    try:
        names = upload_names(filename)
        for group, field in (('Upload', 'files'), ('CreateDocuments', 'Documents')):
            stage = group
            out['contracts'][group] = await _file_contract(group, field)
        stage = 'Download'
        path = '/api/Download/{documentName}/{revision}'
        op, _ = await read_operation_contract('Download', 'GET', path)
        if ('200' not in op['responses'] or
                {p['name'] for p in op.get('parameters', []) if p.get('required')} != {'documentName', 'revision'}):
            raise ValueError('下载契约变化。')
        out['contracts']['Download'] = {'method': 'GET', 'path': path}
        stage = 'journal'
        out['prior_submission'] = any(_submitted_checksums(names))
        stage = 'Documents'
        out['name_exists'] = bool(await document_name_matches(names))
        out.update(complete=True, state='blocked' if out['prior_submission'] or out['name_exists']
                   else 'no_conflicts_detected')
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, sqlite3.Error, OSError, httpx.HTTPError):
        out.update(failed_stage=stage, error='预查未完成，请核实文件名、契约、服务权限和本地提交记录。')
    return encode(out)


@mcp.tool
async def verify_document_upload(filename: str, view: Literal['verify', 'preflight'] = 'verify') -> str:
    """只读。preflight 查看 Upload、CreateDocuments、下载契约及重名和日志冲突，不传输文件。verify 按原始文件名、提交日志和版本1下载SHA256核对，不重传或清除记录。"""
    if view == 'preflight':
        return await _upload_preflight(filename)
    if view != 'verify':
        return encode({'state': 'unverified', 'verified': False, 'error': '不支持的上传核对视图。'})
    out = {'filename': filename, 'state': 'unverified', 'verified': False,
           'original_request_attribution_verified': False}
    try:
        names = upload_names(filename)
        checksums = _submitted_checksums(names)
        if not checksums:
            raise ValueError('当前部署没有该文件的上传日志。')
        if any(row is None for row in checksums) or len(set(checksums)) != 1:
            raise ValueError('当前部署没有与原文件名匹配的完整上传日志。')
        checksum = checksums[0][0]
        document = await verify_uploaded_document(names, checksum)
        out.update(state='matching_document_verified', verified=True, document=document, sha256=checksum)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, httpx.HTTPError) as exc:
        out['error'] = str(exc) if isinstance(exc, ValueError) else '上传日志或MES文档证据读取失败。'
    return encode(out)


def upload_diagnostic(response):
    # Do not return the raw response, server paths, cookies or echoed business data.
    info = {'http_status': response.status_code, 'response_sha256': hashlib.sha256(response.content).hexdigest()}
    try:
        data = response.json()
    except (ValueError, UnicodeError):
        data = {}
    if isinstance(data, dict):
        code = data.get('errorCode', data.get('ErrorCode'))
        if type(code) in (str, int) and re.fullmatch(r'[0-9]{1,10}', str(code)):
            info['mes_error_code'] = str(code)
    for header in ('x-request-id', 'request-id', 'x-correlation-id'):
        value = response.headers.get(header, '')
        if re.fullmatch(r'[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', value):
            info['request_id'] = value
            break
    return info


@mcp.tool
async def create_document_with_file(filename: str, content_base64: str) -> str:
    """通过正式 CreateDocuments multipart 上传单个文件并创建同名文档，默认版本1。输入为文件名及明确授权的Base64文件内容，解码后最多10MiB；单次提交，按新文档和下载SHA256核实。"""
    out = {'filename': filename, 'submission_state': 'not_submitted', 'verified': False}
    try:
        names = upload_names(filename)
        if not isinstance(content_base64, str) or len(content_base64) > ((MAX_BYTES + 2) // 3) * 4:
            raise ValueError('Base64内容超出支持大小。')
        try:
            content = base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError('文件内容须为标准Base64。') from exc
        if not content or len(content) > MAX_BYTES:
            raise ValueError('文件大小须为1字节到10MiB。')
        aliases = tuple(dict.fromkeys(name.casefold() for name in names))
        checksum = hashlib.sha256(content).hexdigest()
        environment = CAMSTAR_BASE_URL.rstrip('/')
        with attempt_lock(UPLOAD_DB, 'create-documents'), sqlite3.connect(UPLOAD_DB) as journal:
            journal.execute('CREATE TABLE IF NOT EXISTS submitted (environment TEXT, name TEXT, sha256 TEXT, '
                            'PRIMARY KEY(environment,name))')
            if any(journal.execute('SELECT 1 FROM submitted WHERE environment=? AND name=?',
                                   (environment, alias)).fetchone() for alias in aliases):
                raise ValueError('同名文件已有提交记录，请按原名称核实文档和下载内容。')
            if await document_name_matches(names):
                raise ValueError('文档名称已存在。')
            journal.executemany('INSERT INTO submitted VALUES (?,?,?)',
                                [(environment, alias, checksum) for alias in aliases])
            journal.commit()
            out.update(submission_state='unknown', expected_sha256=checksum)
            headers = {key: value for key, value in get_headers().items() if key.casefold() != 'content-type'}
            content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
            response = await get_client().post(environment + '/api/CreateDocuments', headers=headers,
                files={'Documents': (filename, content, content_type)}, timeout=60, follow_redirects=False)
            out['http_status'] = response.status_code
            if response.status_code != 200:
                out['diagnostic'] = upload_diagnostic(response)
            if response.status_code == 400 and "upload folder doesn't exist" in response.text.casefold():
                if not await document_name_matches(names):
                    journal.executemany('DELETE FROM submitted WHERE environment=? AND name=?',
                                        [(environment, alias) for alias in aliases])
                    out.update(submission_state='rejected', blocker='mes_upload_directory_missing',
                               error='MES 上传目录不存在。')
                    return encode(out)
            if response.status_code != 200:
                raise ValueError('上传回执未成功确认，请核对同名文档。')
            document = await verify_uploaded_document(names, checksum)
            out.update(submission_state='verified_created', verified=True, document=document)
    except (ValueError, TypeError, KeyError, AttemptBusy, OSError, sqlite3.Error, httpx.HTTPError) as exc:
        out['error'] = ('上传或核实请求未能完成，请按原名称核实。' if isinstance(exc, httpx.HTTPError) else str(exc))
    return encode(out)
