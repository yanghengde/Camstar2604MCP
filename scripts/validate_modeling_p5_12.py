"""P5-12 authenticated MCP preflight. No create, update or event submission."""
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_definitions as defs


def examples(label):
    return {
        'UserConstants': dict(name='P512_PRECHECK_CONSTANT', dataType=1, variableExpression='42', variableUsage=1),
        'Computations': dict(name='P512_PRECHECK_COMPUTATION', resultName='Total', resultDataType=9,
                             computationExpression='1 + 2', roundingRule=3, decimalScale=2,
                             lowerLimit='0', upperLimit='10', displayLimits=True),
        defs.PORTAL: dict(name='P512_PRECHECK_CATEGORY', yellowMinRange=0, yellowMaxRange=2,
                          categoryNotificationMap=[dict(messageCategoryLabel=label, sequence=1,
                                                        notificationTypes=[1], displayInMessageCenter=True,
                                                        displayInConcierge=False)])
    }


def run():
    rows = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool in ('get_catalog_contract', 'create_catalog_item', 'request_catalog_selection_values', 'list_catalog_items'):
            policy = prev.TOOL_POLICIES[tool]
            if (tool not in schemas or not prev.get_tool_func(tool) or not policy.default_visible
                    or policy.effect != ('create' if tool == 'create_catalog_item' else 'read')):
                raise ValueError(tool)
        labels = json.loads(invoke('list_catalog_items', dict(entity='MessageCategoryLabels', limit=1)))['rows']
        label = dict(name=labels[0]['Name'], instanceId=labels[0]['InstanceID']) if labels else None
        for group, fields in examples(label).items():
            route = 'POST /api/' + group
            if (mapper.match(group, route, 'create')[:2] != ('参数匹配', 'create_catalog_item')
                    or group not in audit.choices(schemas['create_catalog_item']['entity'])):
                raise ValueError(route)
            args = dict(entity=group, operation='create')
            if group != defs.PORTAL or label:
                args['preflight'] = fields
            contract = json.loads(invoke('get_catalog_contract', args))
            if (contract.get('method', '') + ' ' + contract.get('path', '') != route or not contract.get('preflight_supported')
                    or set(fields) - set(contract['writable_fields'])):
                raise ValueError('契约不匹配 ' + group + ' ' + str(contract.get('error', ''))[:100])
            report = contract.get('preflight', {})
            if 'preflight' in args and (report.get('submission_state') != 'not_submitted'
                    or report.get('write_permission') != 'unverified' or report.get('validated_fields') != sorted(fields)):
                raise ValueError('预查未完成 ' + group)
            counts = {}
            for expr, allowed in defs.ENUMS[group].items():
                data = json.loads(invoke('request_catalog_selection_values',
                                         dict(entity=group, selection_values_expression=expr)))
                if not data.get('complete') or {r['Value']: r['Name'] for r in data['values']} != allowed:
                    raise ValueError('现场候选变化 ' + expr)
                counts[expr] = len(allowed)
            rows.append(dict(entity=group, route=route, tool='create_catalog_item', enum_counts=counts,
                             status=report.get('status', 'missing_label'), error_code=report.get('error_code'),
                             submission_state='not_submitted', write_permission='unverified'))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), operations=rows)
    print(report)
    (audit.DOCS / 'modeling-p5-12-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                          encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
