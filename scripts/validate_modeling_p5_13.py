"""Authenticated contract, sample and preflight review. No write calls or stored recipient data."""
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_members as members


def sample(invoke, entity, child=None):
    args = dict(entity=entity, limit=1)
    if child:
        args['concrete_entity'] = child
    result = json.loads(invoke('list_catalog_items', args))
    if 'rows' not in result or result.get('warnings'):
        raise ValueError('取样失败 ' + entity)
    return next(iter(result['rows']), None)


def reference(item):
    ref = dict(name=item['Name'], instanceId=item['InstanceID'])
    if 'Revision' in item:
        ref['revision'] = item['Revision']
    return ref


def create_fields(g, invoke):
    body = dict(name='P513_PRECHECK_' + g)
    if g in members.GENERIC:
        base = {'NamedObjectGroups': 'NamedDataObjectEntitySubEntities', 'UserCodeGroups': 'UserCodes',
                members.REV: 'RevisionedObjectEntitySubEntities'}[g]
        for kind, entity in members.TYPES[g].items():
            item = sample(invoke, base, entity)
            if item:
                body.update(entryType=kind, entries=[reference(item)])
                break
    else:
        employee = sample(invoke, 'Employees')
        if employee:
            body['entries' if g == members.EMPLOYEES else 'employeeRecipients'] = [reference(employee)]
        if g == members.MAIL:
            role = sample(invoke, 'Roles')
            if role:
                body['roleRecipients'] = [reference(role)]
            body['externalRecipients'] = ['example@example.invalid']
    return body


def run():
    rows = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool in ('create_catalog_item', 'update_catalog_item', 'get_catalog_contract',
                     'list_catalog_items', 'get_catalog_item'):
            policy = prev.TOOL_POLICIES[tool]
            if (tool not in schemas or not prev.get_tool_func(tool) or not policy.default_visible
                    or policy.effect != {'create_catalog_item':'create', 'update_catalog_item':'update'}.get(tool, 'read')):
                raise ValueError(tool)
        for g in sorted(members.FIELDS.keys() | {'EMailMessages'}):
            template = g == 'EMailMessages'
            fields = (dict(name='P513_TEST_TEMPLATE', sender='sender@example.invalid', subject='Preview',
                           message='Preview') if template else create_fields(g, invoke))
            item = sample(invoke, g)
            row = dict(entity=g, detail='no_sample', update='no_sample', write_permission='unverified',
                       submission_state='not_submitted', tested_fields=sorted(fields))
            if item:
                view = json.loads(invoke('get_catalog_item', dict(entity=g, instance_id=item['InstanceID'],
                                                                  name=item['Name'], include_details=not template)))
                if not view.get('complete') or (not template and set(members.supported(g)) - view['data'].keys()):
                    raise ValueError('成员明细不完整 ' + g)
                row['detail'] = 'checked'
            for action, route in [('create', 'POST /api/' + g), ('update', 'PUT /api/' + g + '/{key}')]:
                tool = action + '_catalog_item'
                if mapper.match(g, route, action)[:2] != ('参数匹配', tool) or g not in audit.choices(schemas[tool]['entity']):
                    raise ValueError(route)
                args = dict(entity=g, operation=action)
                if action == 'create':
                    args['preflight'] = fields
                elif item:
                    args['preflight'] = dict(instance_id=item['InstanceID'], expected_name=item['Name'],
                                             fields={'subject' if template else 'description': 'P513 read-only check'})
                contract = json.loads(invoke('get_catalog_contract', args))
                required = {'sender','subject','message'} if template else members.writable(g, route.split()[0])
                if (contract.get('method','') + ' ' + contract.get('path','') != route
                        or not contract.get('preflight_supported')
                        or required - set(contract['writable_fields'])):
                    raise ValueError('契约不匹配 ' + route)
                if 'preflight' in args:
                    report = contract['preflight']
                    if report['submission_state'] != 'not_submitted' or report['write_permission'] != 'unverified':
                        raise ValueError(route)
                    row[action] = report.get('error_code') or report['status']
            rows.append(row)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), results=rows)
    print(report)
    (audit.DOCS / 'modeling-p5-13-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
