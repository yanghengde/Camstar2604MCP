"""Read-only P5-14 review. Never call delete_catalog_item or revise_catalog_item."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_deletion as deletion, catalog_image_revision as image
from core.http_client import close_client


async def verify_links():
    try:
        for g in sorted(deletion.RELATED):
            if await deletion.query_rows(deletion.sql(g)) != []:
                raise ValueError('引用查询范围未核实 ' + g)
    finally:
        # TestClient starts MCP on a different event loop.
        await close_client()


def run():
    asyncio.run(verify_links())
    rows = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool, effect in [('delete_catalog_item','delete'), ('revise_catalog_item','update'),
                             ('get_catalog_contract','read'), ('get_catalog_item','read'), ('list_catalog_items','read')]:
            policy = prev.TOOL_POLICIES[tool]
            if not (tool in schemas and prev.get_tool_func(tool) and policy.default_visible and policy.effect == effect):
                raise ValueError(tool)
        for g in sorted(deletion.RELATED | {image.ENTITY}):
            action = 'revise' if g == image.ENTITY else 'delete'
            tool = action + '_catalog_item'
            route = 'PATCH ' + image.PATH if action == 'revise' else f'DELETE /api/{g}/{{key}}'
            if (mapper.match(g, route, action)[:2] != ('参数匹配', tool)
                    or g not in audit.choices(schemas[tool]['entity'])):
                raise ValueError('工具映射不匹配 ' + g)
            contract = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action)))
            if not contract.get('write_enabled') or contract['method'] + ' ' + contract['path'] != route:
                raise ValueError('契约不匹配 ' + g)
            result = dict(entity=g, route=route, tool=tool, submission_state='not_submitted',
                          write_permission='unverified', sample='no_sample')
            if action == 'delete':
                result['reference_checks'] = len(contract['checked_references'])
            page = json.loads(invoke('list_catalog_items', dict(entity=g, limit=1)))
            if 'rows' not in page or page.get('warnings') or (not page['rows'] and not page.get('complete')):
                raise ValueError('无法取样 ' + g)
            if page['rows']:
                sample = page['rows'][0]
                if action == 'delete':
                    review = json.loads(invoke('get_catalog_item', dict(entity=g, instance_id=sample['InstanceID'],
                                                                        name=sample['Name'], view='deletion_impact')))
                    result.update(sample=review.get('decision','unknown'), blockers=len(review.get('blockers', [])),
                                  incomplete_stage=review.get('unknown'))
                else:
                    result['sample'] = 'visible_unverified'
            rows.append(result)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), results=rows)
    print(report)
    (audit.DOCS / 'modeling-p5-14-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                          encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
