"""Validate P4 write inputs locally. Network access is limited to Swagger GETs."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit
from core.modeling_requirements import write_requirements
from tools import catalog_modeling as catalog, factory_modeling as factory

FACTORY = {'ResourceStatusModels', 'ResourceStatusCodes'}
REF = {'name': 'P43_REF'}
REV = dict(REF, revision='A')
NUMBER = dict(lastAssignedSequence=0, lastAssignedSequenceHex='0', numberingRuleType=1, sequenceLength=6)
STEP = dict(sequence=1, taskList=REV)
TASKS = dict(executionMode=1, tasks=[dict(minIterations=1, name='Task', sequence=1, taskType=1)])
EXAMPLES = {
    'ActionRules': dict(expression='1 == 1'),
    'Actions': dict(uiAction={'description': 'Example'}),
    'ActivitySpecs': dict(operation=REF),
    'ApprovalDecisionLists': dict(approvalDecisions=[{'name': 'Accept'}]),
    'ApprovalSheetTemplates': dict(approvalDecisionList=REF),
    'BillOfProcesses': dict(billOfProcessOverrides=[dict(name='Override', spec=REV)]),
    'CarrierStatusCodes': dict(availability=1),
    'ChecklistTemplates': dict(checklistEntries=[dict(name='Check', checklistText='Example')]),
    'DateReqs': dict(maintenanceReason=REF, scheduleDate='2030-01-01T00:00:00Z'),
    'DynamicNumberingRules': NUMBER,
    'EMailNotifications': dict(recipient='test@example.invalid'),
    'ElectronicProcedures': dict(executionMode=1, eProcedureDetails=[STEP]),
    'HistoryViews': dict(histViewHistMainlineDtl=dict(name='HistoryMainline', uiFields=['TxnDate'])),
    'JobOrders': dict(jobModel=REF),
    'MasterRecipes': dict(executionMode=1, eProcedureDetails=[dict(STEP, spec=REV, subSequence=1)]),
    'MfgOrderProcedures': dict(executionMode=1, eProcedureDetails=[STEP]),
    'NumberingRules': NUMBER,
    'OnlineQuerySetups': dict(queryText='SELECT 1 AS Value'),
    'Parts': dict(partQty=1, product=REV),
    'PrintQueues': dict(printQueue='Example'),
    'PrinterLabelDefinitions': dict(labelTemplate='Example'),
    'ProcessTimers': dict(timerType=1),
    'ProductionProcesses': dict(executionMode=1, eProcedureDetails=[STEP]),
    'RecipeLists': TASKS,
    'RecurringDateReqs': dict(frequency=1, maintenanceReason=REF, recurringDatePattern=1),
    'RegulatoryAgencies': dict(decisionTreePageFlow=REF),
    'ReportMappingConfigs': dict(reportMappingConfigFile='example.xml', reportTemplate='Example'),
    'ResourceStatusCodes': dict(availability=1),
    'ResourceStatusModels': dict(initStatusCodes=REF),
    'SPCChartDefs': dict(chartVariable='X', spcChartDisplayOption=1),
    'SPCConnections': dict(dsn='Example', username='P43'),
    'SPCQueries': dict(queryText='SELECT 1 AS Value'),
    'ScaleStatusCodes': dict(availability=1),
    'Scales': dict(uom=REF, workingRangeMax=10, workingRangeMin=0),
    'ScheduledBusinessRules': dict(executionContextId='Example', executionContextType=1, onExecute=REF),
    'Sites': dict(url='https://example.invalid', user=REF),
    'SwitchingRules': dict(switchingRuleDetails=[dict(fromInspectionLevel=REF, toInspectionLevel={'name': 'P43_B'})]),
    'TaskLists': TASKS,
    'Terminals': dict(ipAddress='192.0.2.1'),
    'ThruputReqs': dict(maintenanceReason=REF, qty=1, uom=REF),
    'TrainingRecordStatuses': dict(permission=1),
    'TrainingRequirements': dict(trainers=[REF]),
    'UserQueries': dict(queryText='SELECT 1 AS Value'),
}


def cases():
    for row in audit.load_rows('modeling-p4-recheck.csv'):
        if row['范围'] == '写入契约':
            yield row['分组'], 'revise' if row['归一化操作'].startswith('PATCH') else 'create'


def validate(entity, operation, contract):
    method, path, endpoint, schemas = contract
    schema = catalog.native.request_body_schema(endpoint, schemas, method, path)
    required = set(schema['required'])
    fields = dict(deepcopy(EXAMPLES[entity]), name='P43_EXAMPLE')
    if 'revision' in required:
        fields['revision'] = 'B'
    if operation == 'revise':
        fields['isRevOfRcd'] = False
    alias = 'P43_SAMPLE' if 'password' in required else None

    def normalize(values, secret=alias):
        if entity in FACTORY:
            return factory._payload(entity, values, endpoint, schemas, create=True)
        return catalog._body(entity, values, contract, require_fields=True, password_secret=secret)

    guide = write_requirements(schema, schemas, operation, catalog.DELTA_COLLECTIONS.get(entity, ()),
                               factory=entity in FACTORY, secret=alias is not None)
    normalize(fields)
    checked = 0
    for key in sorted(required):
        if key.endswith('-Expanded'):
            other = fields.copy()
            other[key] = [dict(listItemAction='add', value=row) for row in other.pop(key[:-9])]
            normalize(other)
            continue
        try:
            normalize({k: v for k, v in fields.items() if k != key}, None if key == 'password' else alias)
        except ValueError:
            checked += 1
        else:
            raise ValueError(f'{entity} 未拒绝缺少 {key} 的请求')
    nested = 0
    for key, children in guide.get('nested_required', {}).items():
        for child in children:
            other = deepcopy(fields)
            row = other[key][0] if isinstance(other[key], list) else other[key]
            del row[child]
            try:
                normalize(other)
            except ValueError:
                nested += 1
            else:
                raise ValueError(f'{entity} 未拒绝缺少 {key}.{child} 的请求')
    return guide, checked, nested


async def main():
    rows = []
    for entity, operation in cases():
        module = factory if entity in FACTORY else catalog
        contract = (await module._contract(entity, operation))[:4]
        guide, checked, nested = validate(entity, operation, contract)
        rows.append([
            entity, operation, guide['tool'], ','.join(guide.get('arguments', [])),
            ','.join(guide['required_fields']),
            ' / '.join(f'{k} 或 {v}' for k, v in guide.get('choose_one_per_collection', {}).items()),
            ' / '.join(f"{k}({','.join(v)})" for k, v in guide.get('nested_required', {}).items()),
            ','.join(f'{k}={v}' for k, v in guide.get('references', {}).items()),
            checked, nested, '本地通过，未提交',
        ])
    audit.write_csv('modeling-p4-3-review.csv', [
        '分组', '操作', '工具', '独立参数', 'fields 必填', '集合二选一（增量仅 add）',
        '子对象必填', '引用类型', '顶层缺项拦截', '子项缺项拦截', '结果',
    ], rows)
    print(len(rows), 'contracts,', sum(r[-3] + r[-2] for r in rows), 'omissions rejected')


if __name__ == '__main__':
    asyncio.run(main())
