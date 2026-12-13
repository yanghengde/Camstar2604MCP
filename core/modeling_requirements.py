"""Describe required Modeling inputs without exposing credentials or inventing defaults."""


def supplied(values):
    return {k for k, v in values.items() if v is not None and (not isinstance(v, str) or v.strip())}


def write_requirements(schema, schemas, operation, collections=(), *, factory=False, secret=False):
    required = set(schema.get('required', ()))
    managed = ['name', 'revision', 'isRevOfRcd'] if operation == 'revise' else []
    required.difference_update(managed)
    result = {'tool': 'create_factory_modeling_object' if factory else 'create_catalog_item'}
    if managed:
        result.update(tool='revise_catalog_item', action='create_revision', managed_fields=managed,
                      arguments=['name', 'revision', 'instance_id', 'expected_revision'])
    if secret and 'password' in required:
        required.remove('password')
        result['arguments'] = ['password_secret']
    alternatives, nested, references = {}, {}, {}
    for key in sorted(required):
        if key in collections and key + '-Expanded' in required:
            alternatives[key] = key + '-Expanded'
            required.difference_update((key, key + '-Expanded'))
        if key.endswith('-Expanded'):
            continue
        prop = schema.get('properties', {}).get(key, {})
        item = prop.get('items', prop)
        component = item.get('$ref', '').split('/')[-1]
        if component.endswith('ObjectRef'):
            references[key] = component
        child = schemas.get(component, item)
        children = [k for k in child.get('required', ()) if not k.endswith('-Expanded')]
        if children:
            nested[key] = children
            for field in children:
                ref = child.get('properties', {}).get(field, {}).get('$ref', '').split('/')[-1]
                if ref.endswith('ObjectRef'):
                    references[f'{key}.{field}'] = ref
    result['required_fields'] = sorted(required)
    if alternatives:
        result.update(choose_one_per_collection=alternatives, listItemAction='add')
    if nested:
        result['nested_required'] = nested
    if references:
        result['references'] = references
    return result
