import json
import unittest
from unittest.mock import AsyncMock, patch

from tools import mfgorders


class MfgOrderPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_includes_product_revision(self):
        request_mock = AsyncMock(return_value="ok")

        with patch.object(mfgorders, "request", request_mock):
            result = await mfgorders.create_mfgorder(
                name="MO-001",
                product_name="WM-900A",
                product_revision="A",
                qty=80,
            )

        self.assertEqual(result, "ok")
        self.assertEqual(
            request_mock.await_args.kwargs["body"],
            {
                "name": "MO-001",
                "product": {"name": "WM-900A", "revision": "A"},
                "qty": 80,
            },
        )

    async def test_body_json_merges_case_insensitively(self):
        request_mock = AsyncMock(return_value="ok")
        body_json = json.dumps(
            {
                "Product": {
                    "Name": "WM-900A",
                    "Revision": "A",
                    "UseRor": False,
                },
                "Qty": 90,
            }
        )

        with patch.object(mfgorders, "request", request_mock):
            await mfgorders.create_mfgorder(
                name="MO-002",
                product_name="WM-900A",
                product_revision="A",
                qty=80,
                body_json=body_json,
            )

        payload = request_mock.await_args.kwargs["body"]
        self.assertNotIn("Product", payload)
        self.assertNotIn("Qty", payload)
        self.assertEqual(payload["qty"], 90)
        self.assertEqual(
            payload["product"],
            {
                "name": "WM-900A",
                "revision": "A",
                "useROR": False,
            },
        )

    async def test_body_json_must_be_an_object(self):
        request_mock = AsyncMock(return_value="ok")

        with patch.object(mfgorders, "request", request_mock):
            result = await mfgorders.create_mfgorder(
                name="MO-003",
                product_name="WM-900A",
                product_revision="A",
                qty=100,
                body_json="[]",
            )

        self.assertEqual(result, "❌ Invalid body_json: expected a JSON object.")
        request_mock.assert_not_awaited()

    async def test_update_endpoints_include_product_revision(self):
        cases = (
            (mfgorders.update_mfgorder, "/api/MfgOrders/MO-004"),
            (mfgorders.update_mfgorder_by_odata_key, "/api/MfgOrders(MO-004)"),
        )

        for update_func, expected_path in cases:
            with self.subTest(update_func=update_func.__name__):
                request_mock = AsyncMock(return_value="ok")
                with patch.object(mfgorders, "request", request_mock):
                    await update_func(
                        key="MO-004",
                        name="MO-004",
                        product_name="WM-900A",
                        product_revision="A",
                        qty=100,
                    )

                self.assertEqual(request_mock.await_args.args[:2], ("PUT", expected_path))
                self.assertEqual(
                    request_mock.await_args.kwargs["body"]["product"],
                    {"name": "WM-900A", "revision": "A"},
                )

    async def test_list_mfgorders_rejects_unknown_odata_fields_before_http(self):
        cases = (
            {"select": "Name,Description,Quantity,Status", "top": 5},
            {"select": "Name,PlannedQty", "orderby": "Name desc"},
            {"select": "Name,Workflow", "top": 10},
            {"orderby": "Quantity desc", "top": 10},
            {"filter_expr": "Quantity gt 100"},
            {"filter_expr": "contains(ProductRevision,'A')"},
            {"filter_expr": "Workflow/Name eq 'WF-WM-900A'"},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                request_mock = AsyncMock(return_value='{"value": []}')
                with patch.object(mfgorders, "request", request_mock):
                    result = await mfgorders.list_mfgorders(**kwargs)
                self.assertIn("Invalid MfgOrderEntity OData property", result)
                self.assertIn("execute_camstar_read_plan", result)
                request_mock.assert_not_awaited()

    async def test_list_mfgorders_rejects_non_expandable_containers_before_http(self):
        request_mock = AsyncMock(return_value='{"value": []}')
        with patch.object(mfgorders, "request", request_mock):
            result = await mfgorders.list_mfgorders(expand="Containers", top=5)
        self.assertIn("Invalid MfgOrderEntity $expand property: Containers", result)
        request_mock.assert_not_awaited()

    async def test_list_mfgorders_allows_valid_summary_and_quoted_filter_literals(self):
        payload = json.dumps({"value": [{"InstanceID": "0001", "Name": "MO-001"}]})
        request_mock = AsyncMock(return_value=payload)
        with patch.object(mfgorders, "request", request_mock):
            result = await mfgorders.list_mfgorders(
                filter_expr="Name eq 'Quantity gt 100'",
                select="InstanceID,Name,Description,IsFrozen",
                expand="MaterialList",
                orderby="Name desc",
                top=5,
            )
        self.assertEqual(result, payload)
        request_mock.assert_awaited_once()

    async def test_list_mfgorders_warns_when_detail_fields_return_empty_or_null(self):
        empty_mock = AsyncMock(return_value=json.dumps({"value": []}))
        with patch.object(mfgorders, "request", empty_mock):
            empty_result = await mfgorders.list_mfgorders(filter_expr="Qty gt 100", top=20)
        self.assertIn("execute_camstar_read_plan", empty_result)

        null_mock = AsyncMock(return_value=json.dumps({"value": [{"Name": "MO-1", "Qty": None}]}))
        with patch.object(mfgorders, "request", null_mock):
            null_result = await mfgorders.list_mfgorders(select="Name,Qty", top=5)
        self.assertIn("execute_camstar_read_plan", null_result)

        populated = json.dumps({"value": [{"Name": "MO-1", "Qty": 200}]})
        populated_mock = AsyncMock(return_value=populated)
        with patch.object(mfgorders, "request", populated_mock):
            populated_result = await mfgorders.list_mfgorders(select="Name,Qty", top=5)
        self.assertEqual(populated_result, populated)

    def test_smart_response_truncation_uses_generic_detail_tool_hint(self):
        from core.response import smart_response
        big = {"value": [{"InstanceID": f"{i:016x}", "Name": f"MO-{i}", "Extra": "x" * 200} for i in range(40)]}
        rendered = smart_response(big)
        self.assertNotIn("Use get_spec(key)", rendered)
        self.assertIn("get_*_details(key)", rendered)


if __name__ == "__main__":
    unittest.main()
