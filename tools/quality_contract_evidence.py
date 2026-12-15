"""Read-only comparison of Swagger write fields and OData navigation."""
from xml.etree import ElementTree

import httpx

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import get_headers, get_client, build_url
from tools.component_corrections import native_contract


async def evidence(service):
    fields = {
        'ModifyProcessObject': [(service, 'ProcessObjectDetails')],
        'UpdateEventChecklist': [(service, 'ExecuteChecklist'), ('ExecuteChecklist', 'ServiceDetails')],
    }[service]
    root, schemas = await native_contract(service)
    try:
        response = await get_client().get(build_url('/api/$metadata', CAMSTAR_SHOPFLOOR_BASE_URL),
                                          headers={**get_headers(), 'Accept': 'application/xml'})
        response.raise_for_status()
        model = ElementTree.fromstring(response.content)
    except (httpx.HTTPError, ElementTree.ParseError) as exc:
        raise ValueError('无法读取 Shopfloor EDM，不能确认契约。') from exc
    result = []
    for owner, field in fields:
        schema = root if owner == service else schemas.get(owner, {})
        prop = schema.get('properties', {}).get(field[0].lower()+field[1:])
        nodes = model.findall(f".//{{*}}EntityType[@Name='{owner}']/*[@Name='{field}']")
        attrs = {k.split('}')[-1]: v for k, v in nodes[0].attrib.items()} if len(nodes) == 1 else {}
        result.append(dict(owner=owner, field=field, swagger_present=prop is not None,
                           swagger_type=(prop or {}).get('$ref', (prop or {}).get('type')),
                           edm_type=attrs.get('Type'), original_type=attrs.get('OriginalType'),
                           field_id=attrs.get('FieldId'), flags=attrs.get('Flags')))
    return dict(service=service, fields=result, write_supported=False,
                reason='对象引用或导航属性无法证明嵌套修改、答案保存和签名契约。')
