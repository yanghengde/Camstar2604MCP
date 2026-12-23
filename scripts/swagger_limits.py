"""Keep non-executable scopes visible on each normalized operation."""
from collections import Counter
import re


DRAFT = {
    'ES_CompoundTxn': '复合事务缺少子事务原子性与逐项回执规则。',
    'ES_ContainerTxn': '容器事务公共模型，需选择具体容器动作。',
    'ES_ResourceTxn': '设备事务公共模型，需选择具体设备动作。',
    'MOMProdDocMaintTxn': '复合事务涉及多文档、文档集与产品，缺逐版本签入锁、附件及部分成功核对。',
    'MfgOrderReassign': '可能自动迁移步骤并改写产品及 BOM，缺新旧订单、在制和谱系的联合核对。',
    'MfgOrderStart': '按容器等级、产品和工厂编号规则自动创建父子容器，缺逐级编号与数量回执，不重复封装 ES_BulkStart。',
    'ProductConversion': '转换涉及产品版本、数量换算和谱系，缺转换后追溯核对。',
    'ResourceComponentSetup': '需核实与已有上料、换料的差异及设备槽位原状态。',
    'isDefectDelete': '缺删除授权和缺陷维修历史保留规则。',
    'isLoadUnloadCarrier': '装卸已有载具 WCF，Update 和 Clear Setup 缺槽位范围与清除后回读依据。',
    'isManageInventory': '库存管理公共入口，已有具体的移除和转移计划。',
    'isManageMaterialQueue': '队列管理公共入口，已有具体装卸计划。',
    'isMaterialRequestAcknowledge': '设计器说明会向 Valor 发送收料确认，缺外部消息防重键与对端回执。设备和队列已有独立收料。',
    'isMaterialRequestTxn': '申请公共入口，已有申请与收料计划。',
    'isMoveStds': '普通单件和批量移动已由 ES_Move、ES_Moves 支持，未核实独立效果及部分成功回执。',
    'isOrderSchedulingTxn': '排程公共入口，已有备注、顺序互换、产线分配及状态变更计划。',
}


def annotate(report, rows):
    reviewed = {r['服务']: r for r in rows('shopfloor-root-designer')}
    for g, cdo in reviewed.items():
        root = report['Shopfloor', g, 'POST /api/' + g]
        if cdo['设计器抽象'] == '是' and root[0] == '已映射':
            raise ValueError(('Abstract Shopfloor root', g))
    previous = {r['分组']: r['限制'] for r in rows('shopfloor-p6-39')}
    for (area, g, op), row in report.items():
        if row[0] not in ('仅契约', '仅草稿', '未映射'):
            continue
        if area == 'Modeling':
            if g.startswith('ES_'):
                reason = ('扩展字典无独立实体回读和维护目标绑定。' if 'Dictionary' in g else
                          '通用基类未绑定具体实体与类型，需使用具体子类。')
            elif g == 'CIOUserQueryMaint':
                reason = '目标与已有 UserQueries 重叠，未确认独立维护效果。'
            elif op.startswith('PATCH'):
                reason = '集合 PATCH 的升版和新增边界未经核实，禁止作为部分更新。'
            elif g == 'CIOListProcessors':
                reason = '必填 listExpression 涉及可执行表达式，缺表达式校验与隔离。'
            else:
                raise ValueError((g, op))
        elif op == 'POST /api/' + g:
            reason = DRAFT.get(g) or previous[g]
            if reviewed.get(g, {}).get('设计器抽象') == '是':
                reason = '设计器标为抽象服务。' + reason
        elif op.startswith('PUT'):
            reason = 'keyed_put，' + row[2]
        elif op.endswith('/Download'):
            reason = '未核实附件归属授权、文件边界与下载响应校验。'
        else:
            event = 'GetESigRequirements' if op.endswith('/AdvancedPerformEvent') else 'GetActions'
            reason = f'服务未声明 {event} 或缺少对应输出字段，不能复用其他服务的表单事件。'
        if not reason:
            raise ValueError((g, op))
        row[2] = reason


def summary(docs, report, live, registered):
    path = docs / 'swagger-mcp-audit.md'
    text = path.read_text(encoding='utf8')
    table = []
    for area in ('Modeling', 'Shopfloor', 'Query', '合计'):
        counts = Counter(v[0] for k, v in report.items() if area in ('合计', k[0]))
        nums = [sum(counts.values()), *(counts[k] for k in ('已映射','审批适配','仅契约','仅草稿','未映射'))]
        table.append('| ' + area + ' | ' + ' | '.join(f'{n:,}' for n in nums) + ' |')
    text = text[:text.index('| Modeling |')] + chr(10).join(table) + text[text.index(chr(10)*2, text.index('| 合计 |')):]
    text = re.sub(r'另复核 P6 中 \d+ 组', f"另复核 P6 中 {len(live['Shopfloor'])-31} 组", text)
    count = sum(map(len, live.values()))
    text = re.sub(r'合计 \d+ 份现场契约、\d+ 组快照', f'合计 {count} 份现场契约、{1161-count} 组快照', text)
    text = re.sub(r'\d+ 个注册工具', f'{registered} 个注册工具', text)
    path.write_text(text, encoding='utf8', newline=chr(10))
