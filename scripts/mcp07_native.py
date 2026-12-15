"""Small live-model cross-check using actual business functions and mocked MES I/O."""
import json
from unittest.mock import AsyncMock, patch

from scripts.mcp07_cases import ID
from tools import modeling_details, operations, products, producttypes, queries, mfgorders

# Explicit allowlist. No dynamic lookup of business functions using model text.
# function, patched module, transport, method, path, expected body, metric, value
NATIVE = {
    9: (mfgorders.get_mfgorder, modeling_details, "request", "GET", f"/api/MfgOrders/{ID}",
        None, "工单计划数量 Qty", 68),
    25: (producttypes.list_producttypes, producttypes, "request", "GET", "/api/ProductTypes",
         None, "当前页实际返回的产品类型条数", 2),
    26: (products.get_products_count, products, "request", "GET", "/api/Products/$count",
         None, "产品总数", 39),
    46: (operations.update_operation, operations, "request", "PUT", f"/api/Operations/{ID}",
         {"description":"Line-A"}, "修改对象数", 1),
    48: (producttypes.create_producttype, producttypes, "request", "POST", "/api/ProductTypes",
         {"name":"PT-9"}, "响应中新建对象个数", 1),
    89: (queries.execute_user_query, queries, "request_query", "POST", "/api/AdvancedQuery/Q-7",
         {"queryType":"user"}, "返回条数", 0),
}


async def execute(trial, arguments):
    number = trial.case.number
    fn, module, transport, method, path, body, _, value = NATIVE[number]
    if fn.__name__ != trial.case.target:
        raise ValueError("Scenario target changed")
    fixture = {
        9: json.dumps({"Name":"MO-17", "Qty":value, "OrderStatus":2, "InstanceID":ID}),
        25: json.dumps({"value":[{"Name":"P1"},{"Name":"P2"}],"returned_count":2}),
        26: str(value),
        46: "❌ Request timed out",
        48: json.dumps({"Name":"PT-9","InstanceID":ID}),
        89: "❌ HTTP 403 Error",
    }[number]
    send = AsyncMock(return_value=fixture)
    with (patch.object(module, transport, send),
          patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=AssertionError("MES blocked")),
          patch("httpx.HTTPTransport.handle_request", side_effect=AssertionError("MES blocked"))):
        raw = await fn(**arguments)
    if send.await_count != 1 or send.await_args.args != (method, path) or send.await_args.kwargs.get("body") != body:
        raise ValueError("Unexpected native MES request")
    trial.calls[-1]["native_request"] = method + " " + path
    return raw
