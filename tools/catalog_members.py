"""Typed catalog group members and e-mail recipients. No message sending or transport writes."""
import re

from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext

MAIL = 'EMailDistributions'
EMPLOYEES = 'EmailGroups'
REV = 'RevisionedObjectGroups'
TYPES = {
    'NamedObjectGroups': {'Customer': 'Customers', 'Vendor': 'Vendors', 'Part': 'Parts',
                          'ProductFamily': 'ProductFamilies', 'DocumentSet': 'DocumentSets'},
    'UserCodeGroups': {'PriorityCode': 'PriorityCodes', 'CommentType': 'CommentTypes',
                       'Occupation': 'Occupations', 'LogEntryType': 'LogEntryTypes'},
    REV: {'Document': 'Documents', 'ProcessTimer': 'ProcessTimers', 'TrainingRequirement': 'TrainingRequirements',
          'TaskList': 'TaskLists', 'Recipe': 'Recipes'},
    EMPLOYEES: {'Employee': 'Employees'},
}
GENERIC = TYPES.keys() - {EMPLOYEES}
FIELDS = {**dict.fromkeys(TYPES, ('entries', 'groups')),
          MAIL: ('employeeRecipients', 'roleRecipients', 'externalRecipients')}
EXTERNAL = 'externalRecipients'
ADDRESS = re.compile(r"[A-Za-z0-9_+%-]+(?:\.[A-Za-z0-9_+%-]+)*@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")


def title(k):
    return k[0].upper() + k[1:]


def supported(g):
    return [title(k) for k in FIELDS[g]] + ([] if g == MAIL else ['ResolvedEntries'])


def writable(g, method):
    if method == 'POST':
        return set(FIELDS[g]) | ({'entryType'} if g in GENERIC else set())
    return {k + '-Expanded' for k in FIELDS[g]}


def check_schema(g, method, props, schemas):
    for k in FIELDS[g]:
        versioned = g == REV and k == 'entries'
        typ = 'String' if k == EXTERNAL else ('RevisionedObjectRef' if versioned else 'NamedObjectRef')
        field = k if method == 'POST' else k + '-Expanded'
        prop = props.get(field, {})
        if prop.get('type') != 'array' or prop.get('readOnly'):
            raise ValueError('现场成员字段契约不匹配。')
        item = prop.get('items', {})
        if method == 'PUT':
            delta = typ + 'ExpandedListItem'
            if item.get('$ref') != '#/components/schemas/' + delta:
                raise ValueError('现场增量类型不匹配。')
            options = schemas[delta]['properties']
            if options['listItemAction'].get('type') != 'string' or (
                    options['index'].get('type') != 'integer' if k == EXTERNAL else
                    options['key'].get('$ref') != '#/components/schemas/NamedObjectRef'):
                raise ValueError('现场增量定位字段不匹配。')
            item = options['value']
        if (item.get('type') != 'string' if k == EXTERNAL else item.get('$ref') != '#/components/schemas/' + typ):
            raise ValueError('现场成员引用类型不匹配。')


def address(value):
    if not isinstance(value, str) or len(value) > 254 or not ADDRESS.fullmatch(value):
        raise ValueError('外部收件人须为单个有效邮箱地址。')
    return value.casefold()


def changed(g, body):
    return [k for k in FIELDS.get(g, ()) if k in body or k + '-Expanded' in body]


def validate(g, method, body):
    from tools.catalog_reads import instance
    keys = changed(g, body)
    if 'entryType' in body and (not keys or body['entryType'] not in TYPES[g]):
        raise ValueError('entryType 须为开放的具体类型并同时提供成员。')
    if method == 'POST' and g in GENERIC and keys and 'entryType' not in body:
        raise ValueError('创建通用组并指定成员时须提供 entryType。')
    for k in keys:
        rows = body[k if method == 'POST' else k + '-Expanded']
        if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError('每个集合一次提交 1 至 100 条，不接受清空整个集合。')
        for row in rows:
            value = row
            delete = False
            if method == 'PUT':
                if not isinstance(row, dict) or row.get('listItemAction') not in ('add', 'delete'):
                    raise ValueError('成员仅支持 add 和 delete。')
                delete = row['listItemAction'] == 'delete'
                field = 'key' if delete and k != EXTERNAL else 'value'
                required = {'listItemAction', field}
                if delete and k == EXTERNAL:
                    required.add('index')
                    if len(rows) != 1 or type(row.get('index')) is not int or row['index'] < 0:
                        raise ValueError('移除外部地址须单独提交原始索引及原地址。')
                if set(row) != required:
                    raise ValueError('增量选择器与操作不匹配。')
                value = row[field]
            if k == EXTERNAL:
                address(value)
                continue
            versioned = g == REV and k == 'entries' and not delete
            allowed = {'name', 'instanceId'} | ({'revision'} if versioned else set())
            if not isinstance(value, dict) or not value or value.keys() - allowed:
                raise ValueError('只接受名称、实例 ID 及适用的固定版本。')
            if 'instanceId' in value:
                instance(value['instanceId'])
            if delete and 'instanceId' not in value:
                raise ValueError('移除成员须提供直接成员的实例 ID。')
            if versioned and 'revision' not in value:
                raise ValueError('版本组必须指定固定 revision。')
            for key in value.keys() - {'instanceId'}:
                text = value[key]
                if not isinstance(text, str) or not text.strip() or text != text.strip() or '\x00' in text:
                    raise ValueError('成员名称或版本无效。')


def identity(row):
    from tools.catalog_reads import instance
    if not isinstance(row, dict):
        raise ValueError('成员不是有效引用。')
    keys = {k.casefold(): v for k, v in row.items()}
    if len(keys) != len(row):
        raise ValueError('成员引用存在歧义。')
    return instance(keys.get('instanceid')).casefold()


def token(k, row):
    return address(row) if k == EXTERNAL else identity(row)


async def snapshot(ctx, g, base, columns, *, writable_target=False):
    from tools.catalog_reads import read, project
    keys = ['InstanceID', 'Name']
    if g in GENERIC:
        keys.append('EntryType')
    if writable_target:
        keys.extend(('IsFrozen', 'InstanceLocked'))
    data = await read(ctx, g, {'$select': ','.join(keys + list(columns))}, base['InstanceID'])
    result = project(data, keys, {k: base[k] for k in keys if k in base})
    if writable_target and (result['IsFrozen'] is not False or result['InstanceLocked'] is not False):
        raise ValueError('组或收件人列表已冻结或锁定。')
    if _has_next_link(data) or any(not isinstance(data.get(k), list) for k in columns):
        raise ValueError('成员列表不完整。')
    for col in columns:
        result[col] = data[col]
    return result


async def details(g, base, requested):
    columns = supported(g) if requested is None else list(dict.fromkeys(requested))
    if not columns or set(columns) - set(supported(g)):
        raise ValueError('可查明细为 ' + ', '.join(supported(g)))
    data = await snapshot(ReadContext(1), g, base, columns)
    out = dict(base)
    for col in columns:
        if col == 'ExternalRecipients':
            out[col] = [{'index': i, 'masked': True} for i in range(len(data[col]))]
        else:
            out[col] = []
            for row in data[col]:
                identity(row)
                out[col].append({key: v for key, v in row.items() if key in (
                    'Name', 'InstanceId', 'InstanceID', 'CDOTypeName', 'Revision', 'UseROR')
                    and isinstance(v, (str, bool))})
    return out


async def resolve(ctx, entity, ref):
    from tools.catalog_reads import read, project
    columns = ['InstanceID', 'Name'] + (['Revision'] if 'revision' in ref else [])
    expected = {title(k): ref[k] for k in ('name', 'revision') if k in ref}
    key = ref.get('instanceId')
    if key:
        data = await read(ctx, entity, {'$select': ','.join(columns)}, key)
        expected['InstanceID'] = key
    else:
        filters = ' and '.join(k + " eq '" + v.replace("'", "''") + "'" for k, v in expected.items())
        page = await read(ctx, entity, {'$select': ','.join(columns), '$filter': filters, '$top': 2})
        if _has_next_link(page) or not isinstance(page.get('value'), list) or len(page['value']) != 1:
            raise ValueError('成员引用未唯一匹配。')
        data = page['value'][0]
    match = project(data, columns, expected)
    ref.update(name=match['Name'], instanceId=match['InstanceID'])
    return match


async def check_children(ctx, g, entry_type, root, children):
    pending = [(child, set()) for child in children]
    seen = set()
    while pending:
        child, ancestors = pending.pop()
        key = identity(child)
        if key in ancestors or key == root:
            raise ValueError('子组存在循环引用。')
        if key in seen:
            continue
        seen.add(key)
        node = await snapshot(ctx, g, child, ['Groups'])
        if g in GENERIC and node['EntryType'] != entry_type:
            raise ValueError('子组类型不一致。')
        for ref in node['Groups']:
            identity(ref)
            pending.append(({'InstanceID': ref.get('InstanceId') or ref.get('InstanceID')}, ancestors | {key}))


async def prepare(g, body, target=None):
    keys = changed(g, body)
    if not keys:
        return None
    ctx = ReadContext(320)
    entry_type = (target or {}).get('EntryType', body.get('entryType'))
    if g in GENERIC and entry_type not in TYPES[g]:
        raise ValueError('无法确认已开放的具体成员类型。')
    columns = [title(k) for k in keys]
    before = await snapshot(ctx, g, target, columns, writable_target=True) if target else {}
    result = {}
    children = []
    for k in keys:
        col = title(k)
        original = before.get(col, [])
        remaining = {token(k, r): r for r in original}
        if len(remaining) != len(original):
            raise ValueError('原成员存在重复记录。')
        touched = set()
        for row in body[k + '-Expanded'] if target else body[k]:
            delete = target and row['listItemAction'] == 'delete'
            value = row['key' if delete and k != EXTERNAL else 'value'] if target else row
            if not delete and k != EXTERNAL:
                if k == 'groups':
                    children.append(await resolve(ctx, g, value))
                else:
                    entity = (TYPES[g][entry_type] if g in GENERIC else
                              'Roles' if k == 'roleRecipients' else 'Employees')
                    await resolve(ctx, entity, value)
            marker = token(k, value)
            if marker in touched or bool(delete) != (marker in remaining):
                raise ValueError('成员重复、已存在或不是直接成员。')
            touched.add(marker)
            if delete:
                old = remaining.pop(marker)
                if k == EXTERNAL:
                    if row['index'] >= len(original) or original[row['index']] != value:
                        raise ValueError('原地址与索引不匹配。')
                    del row['value']
                elif 'name' in value and old.get('Name') != value['name']:
                    raise ValueError('原成员名称不匹配。')
            else:
                remaining[marker] = value
        result[col] = list(remaining.values())
    if children:
        await check_children(ctx, g, entry_type, identity(target) if target else None, children)
    if target and await snapshot(ctx, g, target, columns, writable_target=True) != before:
        raise ValueError('成员已变化，请重新读取。')
    return result
