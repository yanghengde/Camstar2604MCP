import asyncio
import json

import httpx

from scripts.audit_modeling_p0 import FILES, ROOT, audit


def run(handler):
    async def check():
        async with httpx.AsyncClient(base_url="https://test.invalid/Modeling/",
                                     transport=httpx.MockTransport(handler)) as client:
            return await audit(client)
    return asyncio.run(check())


def test_live_diff_get_only():
    def handler(request):
        assert request.method == "GET"
        path = request.url.path
        assert path.startswith("/Modeling/")
        if path.endswith("index.html"):
            urls = [{"name": g} for g in FILES]
            return httpx.Response(200, text="var configObject = JSON.parse('" +
                                  json.dumps({"urls": urls}) + "');")
        if path.endswith("$metadata"):
            types = "".join(f'<EntityType Name="{g}" Abstract="{str(g == "DataCollectionDefs").lower()}"/>'
                            f'<EntitySet Name="{g}" EntityType="test.{g}"/>' for g in FILES)
            return httpx.Response(200, text=f'<Schema xmlns="urn:mock">{types}</Schema>')
        if path.endswith("$count"):
            return httpx.Response(200, json=0)
        name = path.split("/")[-2]
        doc = json.loads((ROOT / "Swagger" / FILES[name]).read_text(encoding="utf-8-sig"))
        if name == "UOMs":
            doc["info"]["version"] = "changed"
        return httpx.Response(200, json=doc)

    result = run(handler)
    assert result["complete"]
    assert "MfgLines" in result["index"]["added"]
    assert result["metadata"]["entity_sets"]["DataCollectionDefs"]["abstract"]
    assert "version" in result["targets"]["UOMs"]["changed_fields"]
    assert result["targets"]["Resources"]["changed_fields"] == []
    assert result["targets"]["Resources"]["count_probe"]["shape"] == "integer"


def test_no_false_diff_or_error_payload_on_failure():
    def handler(request):
        if request.url.path.endswith("index.html"):
            return httpx.Response(200, text="login page")
        if request.url.path.endswith("UOMs/swagger.json"):
            return httpx.Response(403, text="private")
        raise httpx.ConnectTimeout("private")

    result = run(handler)
    assert not result["complete"]
    assert "removed" not in result["index"]
    assert result["targets"]["UOMs"]["live"]["status"] == 403
    assert result["targets"]["Resources"]["changed_fields"] is None
    assert "private" not in json.dumps(result)
