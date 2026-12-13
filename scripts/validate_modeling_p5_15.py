"""P5-15. Read contracts and preflight only. Never invoke a write tool."""
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_changes as changes


def run():
    results = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool, effect in [('create_catalog_item', 'create'), ('update_catalog_item', 'update'),
                             ('get_catalog_contract', 'read'), ('list_catalog_items', 'read')]:
            policy = prev.TOOL_POLICIES[tool]
            if not (tool in schemas and prev.get_tool_func(tool) and policy.default_visible and policy.effect == effect):
                raise ValueError(tool)
        for g in sorted(changes.SPC | {'isImages'}):
            page = json.loads(invoke('list_catalog_items', dict(entity=g, limit=10)))
            if 'rows' not in page or page.get('warnings') or (not page['rows'] and not page.get('complete')):
                raise ValueError('无法核实列表 ' + g)
            sample = next((r for r in page['rows'] if not r['Name'].upper().startswith('CDX-C6-MODEL-')
                           and r.get('IsRevOfRcd', True) is True), None)
            for action in (['update'] if g == 'isImages' else ['create', 'update']):
                tool = action + '_catalog_item'
                route = f'POST /api/{g}' if action == 'create' else f'PUT /api/{g}/{{key}}'
                if (mapper.match(g, route, action)[:2] != ('参数匹配', tool)
                        or g not in audit.choices(schemas[tool]['entity'])):
                    raise ValueError(route)
                args = dict(entity=g, operation=action)
                contract = json.loads(invoke('get_catalog_contract', args))
                if (not contract.get('write_enabled') or not contract.get('preflight_supported')
                        or contract['method'] + ' ' + contract['path'] != route):
                    raise ValueError('契约不匹配 ' + route)
                status = 'no_eligible_sample' if page['rows'] else 'no_sample'
                if action == 'create':
                    args['preflight'] = dict(name='P515_PREVIEW_' + g, description='Preview')
                elif sample:
                    args['preflight'] = dict(instance_id=sample['InstanceID'], expected_name=sample['Name'],
                                             fields={'description': 'Preview'})
                    if g == 'isImages':
                        args['preflight']['expected_revision'] = sample['Revision']
                if 'preflight' in args:
                    check = json.loads(invoke('get_catalog_contract', args))
                    status = check.get('preflight', {}).get('status', 'blocked')
                results.append(dict(route=route, tool=tool, fields=contract['writable_fields'], preflight=status,
                                    submission_state='not_submitted', write_permission='unverified'))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), results=results)
    print(report)
    (audit.DOCS / 'modeling-p5-15-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                          encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
