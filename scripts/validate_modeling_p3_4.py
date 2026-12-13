"""P3-4. Check maintenance contracts and identity-only selections, never run a write or event."""
import asyncio
from collections import Counter, defaultdict
import json
import logging
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import maintenance_catalog as scope
from core.http_client import request
from scripts import audit_modeling_p3 as p3
from tools import catalog_modeling as catalog, modeling_maintenance as native
from tools.modeling_details import raw_json


async def sample(g):
    if g not in scope.SELECTION_TYPES:
        return scope.CONTRACT_ONLY[g]
    data = json.loads(await catalog.request_catalog_selection_values(g, 'ObjectToChange', maintenance=True))
    field = data.get('ObjectToChange', {})
    values = field.get('SelectionValuesEx')
    if not isinstance(values, list):
        raise ValueError(f'{g} 选择值复验失败')
    if field.get('RecordCount', 0) > len(values):
        return '部分候选'
    return '有候选' if values else '空候选'


async def check(g):
    raw = await request('GET', f'/swagger/{g}/swagger.json', response_formatter=raw_json)
    return inspect_service(g, json.loads(raw)), await sample(g)


async def run():
    limit = asyncio.Semaphore(3)

    async def bounded(g):
        async with limit:
            return await check(g)

    groups = sorted(scope.REVIEW_SERVICES)
    return dict(zip(groups, await asyncio.gather(*(bounded(g) for g in groups))))


def inspect_service(g, doc):
    description = doc['info']['description']
    if not description.startswith('<b>List of events: </b>'):
        raise ValueError(g)
    names = sorted({v.strip() for v in description.split('</b>')[-1].split(';') if v.strip()})
    if not names or not all(re.fullmatch(r'[a-zA-Z_]\w*', name) for name in names):
        raise ValueError(g)
    service = native.MaintenanceService(g, '', 'item')
    schemas = doc['components']['schemas']
    models = {}
    for operation in native.ROUTES:
        keys = [True, False] if operation in ('perform_event', 'advanced_event') else [operation == 'update']
        for keyed in keys:
            for fmt in (['path', 'odata'] if keyed else ['path']):
                method, path = native._route(service, operation, '0' * 16 if keyed else None, fmt)
                op = doc['paths'][path][method.lower()]
                schema = native.request_body_schema(op, schemas, method, path)
                ref = op['requestBody']['content']['application/json']['schema']['$ref'].split('/')[-1]
                key = method + ' ' + path.replace('({key})', '/{key}')
                if not schema.get('properties') or models.setdefault(key, ref) != ref:
                    raise ValueError(f'{g} 路径模型不一致')
    return models, names


# P2 already evaluated the common names. Keep additional decisions scoped to their service.
SPECIAL = {
    'ActivityTmpltDispMaint': ('模板专用流程', '按审批、清单、规则和角色上下文分别核对，预览与保存分开验收。'),
    'DictionaryMaint': ('字典专用流程', '加载工作集需要语言范围，清理孤立标签需要引用证据和删除确认。'),
    'ModelingESigReqMaint': ('内部签名流程', '签名要求依赖当前身份和业务对象，不能以通用参数传入签名。'),
    'OrganizationMaint': ('组织名称变更', '先核对依赖对象和更名副作用，不单独调用更名事件。'),
    'ResourceStatusCodeMaint': ('内部状态校验', '沿用设备状态配置校验，单独验证不表示已保存。'),
    'SetSessionFilterTagMaint': ('角色范围变更', '需要权限边界、原角色快照及变更审计。'),
    'V4_ServiceSecurity': ('安全管理流程', '读写与复制权限均需要独立授权和范围审计。'),
    'WIPMsgMaint': ('消息明细流程', '父对象、标签与工序键需要明确定位，批量保存及清空分开评估。'),
    'isImageMaint': ('图像文件流程', '图像的上传下载需核实存储及所有权，不能直接套用文档接口。'),
}


def reports(results):
    previous = {r['事件名']: r for r in p3.load_rows('modeling-p2-events.csv')}
    matrix = {(r['分组'], r['归一化操作']): r for r in p3.load_rows('modeling-p3-operations.csv')
              if r['分组'] in scope.REVIEW_SERVICES}
    operations = []
    services = defaultdict(list)
    for g, ((models, names), sample_result) in sorted(results.items()):
        for key, model in sorted(models.items()):
            r = matrix.pop((g, key))
            if model != r['请求模型']:
                raise ValueError(f'请求模型变更 {key}')
            op = {'event': 'perform_event', 'advanced': 'advanced_event',
                  'native_update': 'update', 'selection_values': 'selection_values'}[r['动作']]
            selection = op == 'selection_values'
            enabled = selection and g in scope.SELECTION_TYPES
            if r['判定'] != ('原生入口' if enabled else '仅契约'):
                raise ValueError(f'请更新全量矩阵 {key}')
            operations.append([g, key, op, str('{key}' in key).lower(), model, r['判定'],
                               'request_catalog_selection_values' if enabled else 'get_catalog_contract',
                               sample_result if selection else '仅核对契约'])
        for name in names:
            services[name].append(g)
    if matrix or set(results) != scope.REVIEW_SERVICES:
        raise ValueError('服务范围与矩阵不一致')
    events = []
    for name, groups in sorted(services.items()):
        if name in previous:
            decision, note = previous[name]['建议'], previous[name]['适用边界']
            source = 'P2 同名参考'
        elif len(groups) == 1 and groups[0] in SPECIAL:
            decision, note = SPECIAL[groups[0]]
            source = 'P3-4 服务专项'
        else:
            raise ValueError(f'新事件需要评审 {name}')
        events.append([name, len(groups), '、'.join(groups), source, decision, note])
    return operations, events


def save(results):
    operations, events = reports(results)
    p3.write_csv('modeling-p3-4-review.csv',
                 ['分组', '归一化操作', 'operation', 'keyed', '请求模型', '判定', '入口', '验证'], operations)
    p3.write_csv('modeling-p3-4-events.csv',
                 ['事件名', '声明服务数', '声明服务', '依据', '建议', '适用边界'], events)
    print(len(operations), len(events), sum(row[1] for row in events), Counter(row[-1] for row in operations))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    save(asyncio.run(run()))
