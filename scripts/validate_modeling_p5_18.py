"""GET-only contract review. Never load real special profiles or invoke a write tool."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev, validate_modeling_p5_16 as checks
from tools import catalog_special as special


def run():
    entities = special.CREATE | {'SetSessionFilterTags', 'SPCControls'}
    edm = asyncio.run(checks.metadata(entities))
    rows = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool, effect in [('create_catalog_item','create'), ('update_catalog_item','update'),
                             ('get_catalog_contract','read')]:
            policy = prev.TOOL_POLICIES[tool]
            if not (prev.get_tool_func(tool) and policy.default_visible and policy.effect == effect
                    and (effect == 'read' or 'special_profile' in schemas[tool])):
                raise ValueError(tool)
        for g in sorted(entities):
            for action, method in [('create','POST'), ('update','PUT')]:
                if action == 'update' and g in (special.SUMMARY, special.IMAGE):
                    continue
                tool = action + '_catalog_item'
                enabled = special.handles(g, method)
                route = method + ' /api/' + g + ('/{key}' if action=='update' else '')
                contract = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action)))
                if (contract.get('write_enabled') is not enabled or contract['method']+' '+contract['path'] != route
                        or (g in audit.choices(schemas[tool]['entity'])) != enabled):
                    raise ValueError('契约不匹配 ' + route)
                row = dict(route=route, enabled=enabled, submission_state='not_submitted', write_permission='unverified')
                if enabled:
                    if (mapper.match(g, route, action)[:2] != ('参数匹配', tool)
                            or not contract.get('preflight_supported') or not contract.get('special_profile_required')):
                        raise ValueError(route)
                    columns = {'InstanceID','Name','Description','Notes','IsFrozen','InstanceLocked'}
                    columns.update(special.column(k) for k in special.OUTPUT[g])
                    columns.update(special.SNAPSHOT.get(g, set()))
                    if columns - edm[g]:
                        raise ValueError(str((route, columns - edm[g])))
                    row.update(tool=tool, fields=contract['writable_fields'], edm_verified=True)
                else:
                    row['blocker'] = contract['blocker']
                    if g == 'SetSessionFilterTags' and 'name' not in contract['required_readonly']:
                        raise ValueError('会话身份契约已变化')
                rows.append(row)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), results=rows)
    print(len(rows), 'checked', sum(r['enabled'] for r in rows), 'enabled')
    (audit.DOCS/'modeling-p5-18-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                        encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
