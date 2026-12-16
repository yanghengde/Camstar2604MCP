"""Registry of importable MES models and automatic Excel model/column detection.

Pure read-only schema metadata and deterministic heuristic matching. Never performs
any business write or silently invents missing required values.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any


@dataclass(frozen=True)
class FieldSpec:
    """Metadata for a single importable logical field."""
    key: str
    label: str
    wire_name: str
    kind: str = "string"  # string | integer | number | boolean | date | status | issue_control | named_ref | revisioned_ref_name | revisioned_ref_rev
    required: bool = False
    signature: bool = False  # Distinctive field that strongly identifies this model
    ref_entity: str = ""  # Target MES OData collection for references
    ref_group: str = ""   # Pairs revisioned_ref_name and revisioned_ref_rev (e.g. "product", "workflow", "bom", "spec", "phantom_bill")
    aliases: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class ImportModelSpec:
    """Declarative specification for an importable MES entity."""
    entity_type: str
    display_name: str
    mode: str  # "flat" | "workflow" | "bom"
    revisioned: bool
    dependency_level: int  # Topological import order (lower imports first)
    sheet_aliases: tuple[str, ...]
    fields: tuple[FieldSpec, ...]
    has_swagger_schema: bool = False
    supports_replace_children: bool = False
    description: str = ""

    @property
    def field_map(self) -> dict[str, FieldSpec]:
        return {f.key: f for f in self.fields}

    @property
    def required_keys(self) -> set[str]:
        return {f.key for f in self.fields if f.required}

    @property
    def signature_keys(self) -> set[str]:
        return {f.key for f in self.fields if f.signature}


def _norm(text: str) -> str:
    """Normalize column/sheet names for case- and punctuation-insensitive matching."""
    cleaned = re.sub(r"[\s_\-\.\*/\\:：()（）\[\]【】#]+", "", str(text or "").strip().casefold())
    return cleaned


def _tokens(text: str) -> set[str]:
    """Split English camelCase/snake_case and CJK chunks into comparable tokens."""
    raw = str(text or "").strip()
    if not raw:
        return set()
    # Split camelCase
    split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    parts = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", split_camel.casefold())
    tokens: set[str] = set()
    for p in parts:
        tokens.add(p)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", p):
            # Add 2-char CJK bigrams for fuzzy Chinese column matching
            for i in range(len(p) - 1):
                tokens.add(p[i : i + 2])
    return tokens


# ---------------------------------------------------------------------------
# First-class MES Import Model Registry
# ---------------------------------------------------------------------------

MODEL_SPECS: dict[str, ImportModelSpec] = {
    "Workflows": ImportModelSpec(
        entity_type="Workflows",
        display_name="工艺路线 (Workflow)",
        mode="workflow",
        revisioned=True,
        dependency_level=3,
        has_swagger_schema=True,
        supports_replace_children=True,
        sheet_aliases=(
            "workflow", "workflows", "route", "routes", "routing",
            "工艺路线", "工作流", "路线", "制程路线", "工艺流程",
        ),
        description="线性工艺路线（按路线名称+版本聚合多行步骤，绑定 Spec 并按顺序串联路径）。",
        fields=(
            FieldSpec("workflow_name", "路线名称", "name", "string", required=True, signature=True,
                      aliases=("workflow", "workflowname", "routename", "工艺路线", "工艺路线名称", "路线名称", "路线名", "工作流名称", "工作流", "路线编码")),
            FieldSpec("workflow_revision", "路线版本", "revision", "string", required=True, signature=True,
                      aliases=("workflowrev", "workflowrevision", "routerevision", "路线版本", "工作流版本", "工艺路线版本", "版本", "rev", "revision")),
            FieldSpec("step_name", "步骤名称", "stepName", "string", required=True, signature=True,
                      aliases=("step", "stepname", "步骤", "步骤名称", "步骤名", "站点名称", "工步名称", "工步", "工序名称", "工序名", "operationname", "processname")),
            FieldSpec("spec_name", "工艺规范名称", "spec", "revisioned_ref_name", required=True, signature=True,
                      ref_entity="Specs", ref_group="spec",
                      aliases=("spec", "specname", "工艺规范", "规格", "规格名称", "规范名称", "工序规范", "规范")),
            FieldSpec("spec_revision", "工艺规范版本", "specRevision", "revisioned_ref_rev", required=False, signature=True,
                      ref_entity="Specs", ref_group="spec",
                      aliases=("specrev", "specrevision", "规格版本", "规范版本", "工艺规范版本")),
            FieldSpec("sequence", "步骤顺序", "sequence", "integer", required=False, signature=True,
                      aliases=("seq", "stepseq", "stepsequence", "order", "序号", "顺序", "步骤序号", "步骤顺序", "工步序号", "工序号", "工步号", "工序序号", "opno", "operationsequence")),
            FieldSpec("workflow_description", "路线描述", "description", "string", required=False,
                      aliases=("workflowdesc", "workflowdescription", "路线描述", "工艺路线描述", "工作流描述", "描述", "说明", "description")),
        ),
    ),
    "BOMs": ImportModelSpec(
        entity_type="BOMs",
        display_name="物料清单 (BOM)",
        mode="bom",
        revisioned=True,
        dependency_level=3,
        has_swagger_schema=False,
        supports_replace_children=True,
        sheet_aliases=(
            "bom", "boms", "billofmaterial", "materiallist",
            "物料清单", "bom清单", "bom明细", "配料表", "用料清单",
        ),
        description="标准物料清单（按 BOM 名称+版本聚合多行子件明细、用量与发料控制）。",
        fields=(
            FieldSpec("bom_name", "BOM名称", "name", "string", required=True, signature=True,
                      aliases=("bom", "bomname", "billname", "bom编码", "bom名称", "物料清单名称", "物料清单编码", "清单名称")),
            FieldSpec("bom_revision", "BOM版本", "revision", "string", required=True, signature=True,
                      aliases=("bomrev", "bomrevision", "billrevision", "bom版本", "物料清单版本", "清单版本", "版本", "revision", "rev")),
            FieldSpec("line_name", "明细行名称", "lineName", "string", required=False, signature=True,
                      aliases=("linename", "itemname", "materialitem", "明细名称", "明细行名称", "行名称", "物料行", "行号", "项次", "项目名")),
            FieldSpec("product_name", "子件产品", "product", "revisioned_ref_name", required=True, signature=True,
                      ref_entity="Products", ref_group="product",
                      aliases=("component", "componentproduct", "material", "materialproduct", "partnumber", "childproduct", "product", "productname",
                               "子件", "子件料号", "子件编码", "子件产品", "组件料号", "组件", "物料", "物料编码", "物料名称", "原料料号", "耗用物料")),
            FieldSpec("product_revision", "子件版本", "productRevision", "revisioned_ref_rev", required=False,
                      ref_entity="Products", ref_group="product",
                      aliases=("componentrev", "componentrevision", "materialrev", "productrev", "productrevision",
                               "子件版本", "组件版本", "物料版本", "料号版本")),
            FieldSpec("quantity", "需求用量", "qtyRequired", "number", required=True, signature=True,
                      aliases=("qtyrequired", "qty", "quantity", "usage", "用量", "需求用量", "单位用量", "标准用量", "数量", "需求数量")),
            FieldSpec("issue_control", "发料控制", "issueControl", "issue_control", required=True, signature=True,
                      aliases=("issuecontrol", "issuetype", "发料控制", "发料方式", "投料控制", "投料方式", "领料控制", "扣料方式")),
            FieldSpec("unit", "计量单位", "uom", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("uom", "unit", "uomname", "单位", "计量单位", "主单位")),
            FieldSpec("unit2", "第二单位", "uoM2", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("uom2", "unit2", "第二单位", "副单位")),
            FieldSpec("quantity2", "第二用量", "qty2Required", "number", required=False,
                      aliases=("qty2required", "qty2", "quantity2", "第二用量", "副用量")),
            FieldSpec("spec_name", "装配工艺规范", "spec", "revisioned_ref_name", required=False,
                      ref_entity="Specs", ref_group="spec",
                      aliases=("spec", "specname", "装配规范", "投料规范", "工艺规范", "规范名称")),
            FieldSpec("spec_revision", "装配规范版本", "specRevision", "revisioned_ref_rev", required=False,
                      ref_entity="Specs", ref_group="spec",
                      aliases=("specrev", "specrevision", "装配规范版本", "规范版本")),
            FieldSpec("phantom_bill_name", "虚拟BOM", "phantomBill", "revisioned_ref_name", required=False, signature=True,
                      ref_entity="BOMs", ref_group="phantom_bill",
                      aliases=("phantombill", "phantombom", "虚拟bom", "幻影bom", "虚拟物料清单")),
            FieldSpec("phantom_bill_revision", "虚拟BOM版本", "phantomBillRevision", "revisioned_ref_rev", required=False,
                      ref_entity="BOMs", ref_group="phantom_bill",
                      aliases=("phantombillrev", "phantombomrev", "虚拟bom版本", "幻影bom版本")),
            FieldSpec("reference_designator", "位号", "referenceDesignator", "string", required=False, signature=True,
                      aliases=("refdes", "referencedesignator", "designator", "位号", "参考位号", "贴片位号", "元件位号")),
            FieldSpec("assembly_sequence", "装配顺序", "assemblySequence", "integer", required=False, signature=True,
                      aliases=("assemblysequence", "assemblyseq", "seq", "装配顺序", "装配序号", "序号")),
            FieldSpec("scrap_percent", "损耗率(%)", "scrapPercent", "number", required=False, signature=True,
                      aliases=("scrappercent", "scraprate", "损耗率", "报废率", "损耗百分比")),
            FieldSpec("setup_quantity", "备料数量", "setupQty", "number", required=False,
                      aliases=("setupqty", "setupquantity", "备料数量", "准备用量")),
            FieldSpec("allow_over_consumption", "允许超领", "allowOverConsumption", "boolean", required=False,
                      aliases=("allowoverconsumption", "允许超领", "允许超耗")),
            FieldSpec("allow_under_consumption", "允许欠领", "allowUnderConsumption", "boolean", required=False,
                      aliases=("allowunderconsumption", "允许欠领", "允许少耗")),
            FieldSpec("allow_substitution", "允许替代", "allowSubstitution", "boolean", required=False,
                      aliases=("allowsubstitution", "允许替代", "允许替代料")),
            FieldSpec("bill_type", "BOM类型", "billType", "named_ref", required=False, signature=True,
                      ref_entity="BillTypes",
                      aliases=("billtype", "bomtype", "bom类型", "清单类型")),
            FieldSpec("default_product_type", "默认产品类型", "defaultProductType", "named_ref", required=False,
                      ref_entity="ProductTypes",
                      aliases=("defaultproducttype", "默认产品类型")),
            FieldSpec("description", "BOM描述", "description", "string", required=False,
                      aliases=("bomdescription", "description", "描述", "说明", "bom描述")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("eco", "工程变更号", "eco", "string", required=False,
                      aliases=("eco", "ecn", "工程变更号", "变更单号")),
            FieldSpec("status", "状态", "status", "status", required=False,
                      aliases=("status", "状态", "启用状态")),
        ),
    ),
    "Products": ImportModelSpec(
        entity_type="Products",
        display_name="产品 (Product)",
        mode="flat",
        revisioned=True,
        dependency_level=4,
        has_swagger_schema=True,
        sheet_aliases=(
            "product", "products", "partmaster", "sku", "item",
            "产品", "产品主数据", "产品信息", "产品资料", "料号", "物料主数据", "成品",
        ),
        description="产品主数据（每行一个产品版本，支持自动解析产品类型、默认工艺路线、BOM、单位等引用）。",
        fields=(
            FieldSpec("name", "产品名称/料号", "name", "string", required=True,
                      aliases=("product", "productname", "productcode", "partno", "sku", "itemcode", "name",
                               "产品", "产品名称", "产品编码", "料号", "物料编码", "品号", "名称")),
            FieldSpec("revision", "产品版本", "revision", "string", required=True,
                      aliases=("productrev", "productrevision", "rev", "revision", "产品版本", "版本号", "版本")),
            FieldSpec("product_type", "产品类型", "productType", "named_ref", required=True, signature=True,
                      ref_entity="ProductTypes",
                      aliases=("producttype", "producttypename", "type", "产品类型", "物料类型", "类型")),
            FieldSpec("description", "产品描述", "description", "string", required=False,
                      aliases=("productdesc", "productdescription", "description", "产品描述", "描述", "规格描述", "说明", "品名")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("status", "状态", "status", "status", required=False,
                      aliases=("status", "状态", "启用状态")),
            FieldSpec("eco", "工程变更号", "eco", "string", required=False,
                      aliases=("eco", "ecn", "工程变更号", "变更号")),
            FieldSpec("workflow_name", "工艺路线", "workflow", "revisioned_ref_name", required=False, signature=True,
                      ref_entity="Workflows", ref_group="workflow",
                      aliases=("workflow", "workflowname", "route", "工艺路线", "工艺路线名称", "路线", "默认工艺路线")),
            FieldSpec("workflow_revision", "工艺路线版本", "workflowRevision", "revisioned_ref_rev", required=False,
                      ref_entity="Workflows", ref_group="workflow",
                      aliases=("workflowrev", "workflowrevision", "路线版本", "工艺路线版本")),
            FieldSpec("bom_name", "关联BOM", "bom", "revisioned_ref_name", required=False, signature=True,
                      ref_entity="BOMs", ref_group="bom",
                      aliases=("bom", "bomname", "物料清单", "关联bom", "bom名称", "bom编码")),
            FieldSpec("bom_revision", "关联BOM版本", "bomRevision", "revisioned_ref_rev", required=False,
                      ref_entity="BOMs", ref_group="bom",
                      aliases=("bomrev", "bomrevision", "bom版本", "物料清单版本")),
            FieldSpec("product_family", "产品族", "productFamily", "named_ref", required=False, signature=True,
                      ref_entity="ProductFamilies",
                      aliases=("productfamily", "family", "产品族", "产品系列")),
            FieldSpec("uom", "默认单位", "uom", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("uom", "unit", "单位", "计量单位", "默认单位")),
            FieldSpec("std_start_qty", "标准开工数量", "stdStartQty", "number", required=False, signature=True,
                      aliases=("stdstartqty", "标准开工数量", "默认开工数量", "批量")),
            FieldSpec("std_start_uom", "开工单位", "stdStartUOM", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("stdstartuom", "开工单位")),
            FieldSpec("std_start_level", "标准开工层级", "stdStartLevel", "named_ref", required=False, signature=True,
                      ref_entity="ContainerLevels",
                      aliases=("stdstartlevel", "containerlevel", "标准开工层级", "开工层级", "容器层级")),
            FieldSpec("customer", "客户", "customer", "named_ref", required=False,
                      ref_entity="Customers",
                      aliases=("customer", "customername", "客户", "客户名称")),
            FieldSpec("model_number", "型号", "modelNumber", "string", required=False, signature=True,
                      aliases=("modelnumber", "model", "型号", "产品型号")),
            FieldSpec("catalog_number", "目录号", "catalogNumber", "string", required=False,
                      aliases=("catalognumber", "目录号")),
            FieldSpec("lot_controlled", "批次管控", "lotControlled", "boolean", required=False, signature=True,
                      aliases=("lotcontrolled", "批次管控", "批次管理")),
            FieldSpec("serial_controlled", "序列号管控", "serialControlled", "boolean", required=False, signature=True,
                      aliases=("serialcontrolled", "序列号管控", "单件管控", "sn管控")),
            FieldSpec("mfg_order_required", "必须关联工单", "mfgOrderRequired", "boolean", required=False,
                      aliases=("mfgorderrequired", "必须工单", "工单必选")),
            FieldSpec("std_cost", "标准成本", "stdCost", "number", required=False,
                      aliases=("stdcost", "标准成本")),
            FieldSpec("target_cycle_time", "目标节拍", "targetCycleTime", "number", required=False,
                      aliases=("targetcycletime", "目标节拍", "标准节拍")),
        ),
    ),
    "MfgOrders": ImportModelSpec(
        entity_type="MfgOrders",
        display_name="生产工单 (MfgOrder)",
        mode="flat",
        revisioned=False,
        dependency_level=5,
        has_swagger_schema=True,
        sheet_aliases=(
            "mfgorder", "mfgorders", "workorder", "workorders", "productionorder", "mo", "wo",
            "工单", "生产工单", "制造工单", "制造订单", "生产订单", "工单导入", "工单清单",
        ),
        description="生产工单（每行一条工单，自动解析产品固定版本、单位、产线、计划日期等引用）。",
        fields=(
            FieldSpec("name", "工单号", "name", "string", required=True,
                      aliases=("mfgorder", "mfgordername", "ordername", "orderno", "workorder", "wo", "mo", "name",
                               "工单", "工单号", "工单编号", "工单名称", "生产工单", "订单号", "制造单号", "名称")),
            FieldSpec("product_name", "产品名称/料号", "product", "revisioned_ref_name", required=True, signature=True,
                      ref_entity="Products", ref_group="product",
                      aliases=("product", "productname", "productcode", "partno", "sku",
                               "产品", "产品名称", "产品编码", "料号", "生产品号", "产品料号")),
            FieldSpec("product_revision", "产品版本", "productRevision", "revisioned_ref_rev", required=False,
                      ref_entity="Products", ref_group="product",
                      aliases=("productrev", "productrevision", "rev", "revision", "产品版本", "料号版本", "版本")),
            FieldSpec("qty", "计划数量", "qty", "number", required=True, signature=True,
                      aliases=("qty", "quantity", "planqty", "plannedqty", "orderqty", "targetqty",
                               "数量", "计划数量", "工单数量", "生产数量", "订单数量", "排产数量")),
            FieldSpec("qty2", "第二数量", "qty2", "number", required=False,
                      aliases=("qty2", "quantity2", "第二数量", "副数量")),
            FieldSpec("description", "工单描述", "description", "string", required=False,
                      aliases=("description", "orderdesc", "描述", "工单描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("order_status", "工单状态", "orderStatus", "named_ref", required=False, signature=True,
                      ref_entity="OrderStatuses",
                      aliases=("orderstatus", "status", "工单状态", "订单状态", "状态")),
            FieldSpec("order_type", "工单类型", "orderType", "named_ref", required=False, signature=True,
                      ref_entity="OrderTypes",
                      aliases=("ordertype", "工单类型", "订单类型")),
            FieldSpec("priority", "优先级", "priority", "named_ref", required=False, signature=True,
                      ref_entity="PriorityCodes",
                      aliases=("priority", "prioritycode", "优先级", "工单优先级")),
            FieldSpec("uom", "计量单位", "uom", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("uom", "unit", "单位", "计量单位")),
            FieldSpec("uom2", "第二单位", "uoM2", "named_ref", required=False,
                      ref_entity="UOMs",
                      aliases=("uom2", "unit2", "第二单位")),
            FieldSpec("mfg_line", "产线", "mfgLine", "named_ref", required=False, signature=True,
                      ref_entity="MfgLines",
                      aliases=("mfgline", "line", "productionline", "产线", "生产线", "线别", "产线名称")),
            FieldSpec("reporting_factory", "工厂", "reportingFactory", "named_ref", required=False, signature=True,
                      ref_entity="Factories",
                      aliases=("reportingfactory", "factory", "工厂", "汇报工厂", "车间")),
            FieldSpec("planned_start_date", "计划开始时间", "plannedStartDate", "date", required=False, signature=True,
                      aliases=("plannedstartdate", "planstartdate", "startdate", "计划开始时间", "计划开始日期", "计划开工日期", "开工日期")),
            FieldSpec("planned_completion_date", "计划完工时间", "plannedCompletionDate", "date", required=False, signature=True,
                      aliases=("plannedcompletiondate", "planenddate", "duedate", "enddate", "计划完工时间", "计划完工日期", "计划完成日期", "交期", "完工日期")),
            FieldSpec("release_date", "下达时间", "releaseDate", "date", required=False, signature=True,
                      aliases=("releasedate", "下达时间", "下达日期", "发布日期", "发单日期")),
            FieldSpec("po_number", "采购/客户单号", "poNumber", "string", required=False, signature=True,
                      aliases=("ponumber", "po", "采购单号", "po号", "客户po")),
            FieldSpec("customer_reference", "客户参考号", "customerReference", "string", required=False,
                      aliases=("customerreference", "customerref", "客户参考号", "客户单号")),
            FieldSpec("project_code", "项目编码", "projectCode", "string", required=False,
                      aliases=("projectcode", "project", "项目编码", "项目号")),
            FieldSpec("default_lot", "默认批次号", "defaultLot", "string", required=False,
                      aliases=("defaultlot", "lot", "默认批次", "默认批次号", "批次号")),
        ),
    ),
    "Specs": ImportModelSpec(
        entity_type="Specs",
        display_name="工艺规范 (Spec)",
        mode="flat",
        revisioned=True,
        dependency_level=2,
        has_swagger_schema=True,
        sheet_aliases=(
            "spec", "specs", "specification", "specifications",
            "工艺规范", "规范", "规格", "工艺规格", "制程规范",
        ),
        description="工艺规范（每行一个 Spec 版本，必填关联工序 Operation）。",
        fields=(
            FieldSpec("name", "规范名称", "name", "string", required=True,
                      aliases=("spec", "specname", "name", "规范", "规范名称", "工艺规范", "工艺规范名称", "规格名称", "名称")),
            FieldSpec("revision", "规范版本", "revision", "string", required=True,
                      aliases=("specrev", "specrevision", "rev", "revision", "规范版本", "工艺规范版本", "规格版本", "版本")),
            FieldSpec("operation", "关联工序", "operation", "named_ref", required=True, signature=True,
                      ref_entity="Operations",
                      aliases=("operation", "operationname", "op", "工序", "工序名称", "关联工序", "所属工序")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "规范描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("status", "状态", "status", "status", required=False,
                      aliases=("status", "状态")),
            FieldSpec("eco", "工程变更号", "eco", "string", required=False,
                      aliases=("eco", "ecn", "工程变更号")),
            FieldSpec("mfg_line", "产线", "mfgLine", "named_ref", required=False,
                      ref_entity="MfgLines",
                      aliases=("mfgline", "产线", "生产线")),
            FieldSpec("resource_group", "设备组", "resourceGroup", "named_ref", required=False, signature=True,
                      ref_entity="ResourceGroups",
                      aliases=("resourcegroup", "设备组", "资源组")),
            FieldSpec("document_set", "文档集", "documentSet", "named_ref", required=False, signature=True,
                      ref_entity="DocumentSets",
                      aliases=("documentset", "文档集", "作业指导书集")),
            FieldSpec("allow_overrides", "允许覆盖", "allowOverrides", "boolean", required=False, signature=True,
                      aliases=("allowoverrides", "允许覆盖")),
            FieldSpec("allow_reprocess", "允许重工", "allowReprocess", "boolean", required=False, signature=True,
                      aliases=("allowreprocess", "允许重工", "允许重复加工")),
            FieldSpec("allow_rework_to", "允许返工到此站", "allowReworkTo", "boolean", required=False, signature=True,
                      aliases=("allowreworkto", "允许返工", "允许返工到此")),
            FieldSpec("auto_close", "自动关闭", "autoClose", "boolean", required=False,
                      aliases=("autoclose", "自动关闭")),
            FieldSpec("auto_component_issue", "自动扣料", "autoComponentIssue", "boolean", required=False,
                      aliases=("autocomponentissue", "自动扣料", "自动发料")),
            FieldSpec("max_queue_time", "最大排队时间", "maxQueueTime", "number", required=False, signature=True,
                      aliases=("maxqueuetime", "最大排队时间", "最大等待时间")),
            FieldSpec("warning_queue_time", "预警排队时间", "warningQueueTime", "number", required=False,
                      aliases=("warningqueuetime", "预警排队时间")),
        ),
    ),
    "Operations": ImportModelSpec(
        entity_type="Operations",
        display_name="工序 (Operation)",
        mode="flat",
        revisioned=False,
        dependency_level=1,
        has_swagger_schema=True,
        sheet_aliases=(
            "operation", "operations", "op", "ops",
            "工序", "工序主数据", "工序定义", "工站", "站点",
        ),
        description="工序主数据（每行一条工序，必填吞吐报工层级 ThruputReportingLevel）。",
        fields=(
            FieldSpec("name", "工序名称", "name", "string", required=True,
                      aliases=("operation", "operationname", "opname", "name", "工序", "工序名称", "工序编码", "工站名称", "名称")),
            FieldSpec("thruput_reporting_level", "报工层级", "thruputReportingLevel", "named_ref", required=True, signature=True,
                      ref_entity="ContainerLevels",
                      aliases=("thruputreportinglevel", "reportinglevel", "containerlevel", "level",
                               "报工层级", "吞吐报工层级", "产出层级", "容器层级", "统计层级")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "工序描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("work_center", "工作中心", "workCenter", "named_ref", required=False, signature=True,
                      ref_entity="WorkCenters",
                      aliases=("workcenter", "工作中心", "工段")),
            FieldSpec("dispatch_rule", "派工规则", "dispatchRule", "named_ref", required=False, signature=True,
                      ref_entity="DispatchRules",
                      aliases=("dispatchrule", "派工规则")),
            FieldSpec("use_queue", "启用排队", "useQueue", "boolean", required=False, signature=True,
                      aliases=("usequeue", "启用排队", "使用队列")),
            FieldSpec("in_transit", "在途点", "inTransit", "boolean", required=False,
                      aliases=("intransit", "在途", "在途点")),
            FieldSpec("inventory_point", "库存点", "inventoryPoint", "boolean", required=False, signature=True,
                      aliases=("inventorypoint", "库存点", "是否库存点")),
            FieldSpec("summary_thruput", "汇总吞吐", "summaryThruput", "boolean", required=False,
                      aliases=("summarythruput", "汇总吞吐")),
            FieldSpec("outside_service_point", "委外点", "outsideServicePoint", "boolean", required=False,
                      aliases=("outsideservicepoint", "委外", "委外点")),
        ),
    ),
    "UOMs": ImportModelSpec(
        entity_type="UOMs",
        display_name="计量单位 (UOM)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        has_swagger_schema=True,
        sheet_aliases=("uom", "uoms", "unit", "units", "单位", "计量单位"),
        description="计量单位基础资料。",
        fields=(
            FieldSpec("name", "单位名称", "name", "string", required=True,
                      aliases=("uom", "uomname", "unit", "unitname", "name", "单位", "单位名称", "单位编码", "计量单位", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "ProductTypes": ImportModelSpec(
        entity_type="ProductTypes",
        display_name="产品类型 (ProductType)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        has_swagger_schema=True,
        sheet_aliases=("producttype", "producttypes", "产品类型", "物料类型"),
        description="产品类型基础资料。",
        fields=(
            FieldSpec("name", "产品类型名称", "name", "string", required=True,
                      aliases=("producttype", "producttypename", "name", "产品类型", "产品类型名称", "类型名称", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "MfgLines": ImportModelSpec(
        entity_type="MfgLines",
        display_name="产线 (MfgLine)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        has_swagger_schema=True,
        sheet_aliases=("mfgline", "mfglines", "productionline", "line", "lines", "产线", "生产线", "线体"),
        description="产线基础资料。",
        fields=(
            FieldSpec("name", "产线名称", "name", "string", required=True,
                      aliases=("mfgline", "mfglinename", "linename", "name", "产线", "产线名称", "产线编码", "生产线", "线别", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "ContainerLevels": ImportModelSpec(
        entity_type="ContainerLevels",
        display_name="容器层级 (ContainerLevel)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        has_swagger_schema=True,
        sheet_aliases=("containerlevel", "containerlevels", "容器层级", "包装层级", "报工层级"),
        description="容器层级基础资料。",
        fields=(
            FieldSpec("name", "层级名称", "name", "string", required=True,
                      aliases=("containerlevel", "levelname", "name", "容器层级", "层级名称", "层级", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("allow_move", "允许移动", "allowMove", "boolean", required=False, signature=True,
                      aliases=("allowmove", "允许移动", "可移站")),
            FieldSpec("is_name_unique", "名称全局唯一", "isNameUnique", "boolean", required=False, signature=True,
                      aliases=("isnameunique", "名称唯一", "容器号唯一")),
            FieldSpec("container_numbering_rule", "编号规则", "containerNumberingRule", "named_ref", required=False, signature=True,
                      ref_entity="NumberingRules",
                      aliases=("containernumberingrule", "numberingrule", "编号规则", "容器编号规则")),
        ),
    ),
    "Customers": ImportModelSpec(
        entity_type="Customers",
        display_name="客户 (Customer)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("customer", "customers", "client", "客户", "客户资料", "客户主数据"),
        description="客户主数据。",
        fields=(
            FieldSpec("name", "客户名称", "name", "string", required=True,
                      aliases=("customer", "customername", "customercode", "name", "客户", "客户名称", "客户编码", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("company", "公司名", "company", "string", required=False, signature=True,
                      aliases=("company", "公司", "公司名称")),
            FieldSpec("contact_name", "联系人", "contactName", "string", required=False, signature=True,
                      aliases=("contact", "contactname", "联系人")),
            FieldSpec("email", "邮箱", "email", "string", required=False,
                      aliases=("email", "邮箱", "电子邮箱")),
            FieldSpec("phone_number", "电话", "phoneNumber", "string", required=False,
                      aliases=("phone", "phonenumber", "tel", "电话", "联系电话")),
        ),
    ),
    "Vendors": ImportModelSpec(
        entity_type="Vendors",
        display_name="供应商 (Vendor)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("vendor", "vendors", "supplier", "suppliers", "供应商", "供应商资料"),
        description="供应商主数据。",
        fields=(
            FieldSpec("name", "供应商名称", "name", "string", required=True,
                      aliases=("vendor", "vendorname", "supplier", "suppliername", "name", "供应商", "供应商名称", "供应商编码", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "ProductFamilies": ImportModelSpec(
        entity_type="ProductFamilies",
        display_name="产品族 (ProductFamily)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("productfamily", "productfamilies", "产品族", "产品系列"),
        description="产品族基础资料。",
        fields=(
            FieldSpec("name", "产品族名称", "name", "string", required=True,
                      aliases=("productfamily", "familyname", "name", "产品族", "产品族名称", "产品系列", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "BillTypes": ImportModelSpec(
        entity_type="BillTypes",
        display_name="BOM类型 (BillType)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("billtype", "billtypes", "bomtype", "bom类型", "清单类型"),
        description="BOM 类型基础资料。",
        fields=(
            FieldSpec("name", "BOM类型名称", "name", "string", required=True,
                      aliases=("billtype", "bomtype", "name", "bom类型", "清单类型", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "OrderTypes": ImportModelSpec(
        entity_type="OrderTypes",
        display_name="工单类型 (OrderType)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("ordertype", "ordertypes", "工单类型", "订单类型"),
        description="工单类型基础资料。",
        fields=(
            FieldSpec("name", "工单类型名称", "name", "string", required=True,
                      aliases=("ordertype", "name", "工单类型", "订单类型", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
        ),
    ),
    "Resources": ImportModelSpec(
        entity_type="Resources",
        display_name="设备/资源 (Resource)",
        mode="flat",
        revisioned=False,
        dependency_level=1,
        sheet_aliases=("resource", "resources", "equipment", "machine", "machines", "设备", "设备主数据", "设备台账", "机台", "资源"),
        description="生产设备/资源主数据。",
        fields=(
            FieldSpec("name", "设备名称", "name", "string", required=True,
                      aliases=("resource", "resourcename", "equipment", "machine", "name", "设备", "设备名称", "设备编码", "机台号", "资源名称", "名称")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "设备描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("resource_family", "设备族", "resourceFamily", "named_ref", required=False, signature=True,
                      ref_entity="ResourceFamilies",
                      aliases=("resourcefamily", "设备族", "资源族", "机台类型")),
            FieldSpec("resource_type", "设备类型", "resourceType", "named_ref", required=False, signature=True,
                      ref_entity="ResourceTypes",
                      aliases=("resourcetype", "设备类型", "资源类型")),
            FieldSpec("factory", "所属工厂", "factory", "named_ref", required=False,
                      ref_entity="Factories",
                      aliases=("factory", "工厂", "所属工厂", "车间")),
            FieldSpec("parent_resource", "父设备", "parentResource", "named_ref", required=False, signature=True,
                      ref_entity="Resources",
                      aliases=("parentresource", "父设备", "上级设备")),
        ),
    ),
    "Employees": ImportModelSpec(
        entity_type="Employees",
        display_name="员工 (Employee)",
        mode="flat",
        revisioned=False,
        dependency_level=0,
        sheet_aliases=("employee", "employees", "user", "users", "staff", "员工", "人员", "操作员", "用户"),
        description="员工/操作员主数据。",
        fields=(
            FieldSpec("name", "员工账号/工号", "name", "string", required=True,
                      aliases=("employee", "employeename", "userid", "username", "name", "员工", "工号", "账号", "用户名", "名称")),
            FieldSpec("full_name", "姓名", "fullName", "string", required=False, signature=True,
                      aliases=("fullname", "姓名", "员工姓名", "真实姓名")),
            FieldSpec("description", "描述", "description", "string", required=False,
                      aliases=("description", "desc", "描述", "说明")),
            FieldSpec("notes", "备注", "notes", "string", required=False,
                      aliases=("notes", "remark", "备注")),
            FieldSpec("email_address", "邮箱", "emailAddress", "string", required=False, signature=True,
                      aliases=("emailaddress", "email", "邮箱", "电子邮箱")),
        ),
    ),
}

# Entities that are too generic (only name/description/notes) to win solely from column names
# without a sheet-name signal or distinctive field match.
_GENERIC_DICTIONARY_MODELS = frozenset({
    "UOMs", "ProductTypes", "MfgLines", "Vendors", "ProductFamilies", "BillTypes", "OrderTypes",
})


def _dynamic_catalog_spec(entity_type: str) -> ImportModelSpec | None:
    """Build a flat ImportModelSpec dynamically for any writable catalog entity."""
    try:
        from typing import get_args
        from tools import catalog_modeling as cm
    except Exception:
        return None
    canonical = {k.casefold(): k for k in cm.EntityService}
    resolved = canonical.get(entity_type.strip().casefold())
    if not resolved:
        return None
    # Flatten RevisionEntity union/Literal args safely
    rev_entities: set[str] = set()
    def _collect(tp):
        args = get_args(tp)
        if not args:
            if isinstance(tp, str):
                rev_entities.add(tp)
            return
        for a in args:
            if isinstance(a, str):
                rev_entities.add(a)
            else:
                _collect(a)
    _collect(cm.RevisionEntity)
    is_rev = resolved in rev_entities
    fields = [
        FieldSpec("name", "名称", "name", "string", required=True, aliases=("name", "名称", "编码")),
    ]
    if is_rev:
        fields.append(FieldSpec("revision", "版本", "revision", "string", required=True, aliases=("revision", "rev", "版本")))
    fields.extend([
        FieldSpec("description", "描述", "description", "string", required=False, aliases=("description", "desc", "描述", "说明")),
        FieldSpec("notes", "备注", "notes", "string", required=False, aliases=("notes", "remark", "备注")),
    ])
    return ImportModelSpec(
        entity_type=resolved,
        display_name=f"目录实体 ({resolved})",
        mode="flat",
        revisioned=is_rev,
        dependency_level=6,
        sheet_aliases=(resolved.casefold(),),
        fields=tuple(fields),
        has_swagger_schema=False,
        description=f"通用目录建模实体 {resolved}（通过标准 OData /api/{resolved} 维护）。",
    )


def resolve_model_spec(entity_type: str) -> ImportModelSpec | None:
    """Resolve an entity name or Chinese/English alias to an ImportModelSpec."""
    raw = str(entity_type or "").strip()
    if not raw:
        return None
    target = _norm(raw)
    # 1. Exact entity_type match (case-insensitive)
    for key, spec in MODEL_SPECS.items():
        if key.casefold() == raw.casefold() or _norm(key) == target:
            return spec
    # 2. Alias match in MODEL_SPECS
    for spec in MODEL_SPECS.values():
        if any(_norm(alias) == target for alias in spec.sheet_aliases):
            return spec
    # 3. Dynamic catalog fallback
    return _dynamic_catalog_spec(raw)


def list_supported_models() -> list[dict[str, Any]]:
    """Return a concise catalog of built-in import models."""
    return [
        {
            "entity_type": spec.entity_type,
            "display_name": spec.display_name,
            "mode": spec.mode,
            "revisioned": spec.revisioned,
            "dependency_level": spec.dependency_level,
            "required_fields": [f.key for f in spec.fields if f.required],
            "supports_replace_children": spec.supports_replace_children,
            "description": spec.description,
        }
        for spec in sorted(MODEL_SPECS.values(), key=lambda s: (s.dependency_level, s.entity_type))
    ]


# ---------------------------------------------------------------------------
# Column & Model Auto-Detection Engine
# ---------------------------------------------------------------------------

def _column_field_score(col_name: str, field_spec: FieldSpec) -> float:
    """Score how well an Excel column header matches a model FieldSpec (0.0 .. 1.0)."""
    col_n = _norm(col_name)
    if not col_n:
        return 0.0
    if col_n in {_norm(field_spec.key), _norm(field_spec.wire_name), _norm(field_spec.label)}:
        return 1.0
    norm_aliases = {_norm(a) for a in field_spec.aliases}
    if col_n in norm_aliases:
        return 0.96

    # Substring match on meaningful aliases (length >= 2 to avoid matching single letters)
    best = 0.0
    for alias in (field_spec.key, field_spec.label, *field_spec.aliases):
        a_n = _norm(alias)
        if len(a_n) < 2:
            continue
        if a_n in col_n or col_n in a_n:
            ratio = min(len(a_n), len(col_n)) / max(len(a_n), len(col_n))
            if ratio >= 0.45:
                best = max(best, 0.68 + 0.22 * ratio)

    # Token Jaccard similarity as fallback
    col_toks = _tokens(col_name)
    if col_toks:
        for alias in (field_spec.key, field_spec.label, *field_spec.aliases):
            a_toks = _tokens(alias)
            if not a_toks:
                continue
            overlap = len(col_toks & a_toks)
            if overlap:
                jaccard = overlap / len(col_toks | a_toks)
                if jaccard >= 0.5:
                    best = max(best, 0.58 + 0.25 * jaccard)
    return round(best, 4)


def _match_columns(columns: list[str], spec: ImportModelSpec) -> tuple[dict[str, str], dict[str, float]]:
    """Optimal greedy 1-to-1 matching between Excel columns and model fields."""
    pairs: list[tuple[float, str, str]] = []
    for col in columns:
        col_str = str(col).strip()
        if not col_str or col_str.casefold().startswith("unnamed:"):
            continue
        for f in spec.fields:
            score = _column_field_score(col_str, f)
            if score >= 0.62:
                # Slight priority boost for required/signature fields on exact ties
                tie_boost = 0.005 if f.required else (0.002 if f.signature else 0.0)
                pairs.append((score + tie_boost, f.key, col_str))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    mapping: dict[str, str] = {}
    scores: dict[str, float] = {}
    used_cols: set[str] = set()
    for score, field_key, col_str in pairs:
        if field_key in mapping or col_str in used_cols:
            continue
        mapping[field_key] = col_str
        scores[field_key] = round(min(1.0, score), 3)
        used_cols.add(col_str)
    return mapping, scores


def _sheet_name_signal(sheet_name: str, spec: ImportModelSpec) -> tuple[float, str | None]:
    """Return (bonus, reason) if sheet name matches model aliases."""
    s_n = _norm(sheet_name)
    if not s_n or s_n in {"sheet", "sheet1", "sheet2", "sheet3", "csv", "data", "数据", "导入", "模板"}:
        return 0.0, None
    if s_n == _norm(spec.entity_type):
        return 0.35, f"工作表名称 '{sheet_name}' 精确匹配 {spec.entity_type}"
    for alias in spec.sheet_aliases:
        a_n = _norm(alias)
        if not a_n:
            continue
        if s_n == a_n:
            return 0.34, f"工作表名称 '{sheet_name}' 匹配别名 '{alias}'"
    for alias in spec.sheet_aliases:
        a_n = _norm(alias)
        if len(a_n) >= 2 and (a_n in s_n or s_n in a_n):
            return 0.24, f"工作表名称 '{sheet_name}' 包含模型关键词 '{alias}'"
    return 0.0, None


def _data_shape_signal(
    spec: ImportModelSpec,
    mapping: dict[str, str],
    sample_rows: list[dict[str, Any]],
) -> tuple[float, list[str]]:
    """Inspect sample values for structural cues (repeated parent keys, numeric qty, etc.)."""
    if not sample_rows:
        return 0.0, []
    bonus = 0.0
    reasons: list[str] = []

    def _vals(field_key: str) -> list[str]:
        col = mapping.get(field_key)
        if not col:
            return []
        return [str(r.get(col, "")).strip() for r in sample_rows if str(r.get(col, "")).strip()]

    # Check repeated parent keys -> strong signal for grouped models (Workflows / BOMs)
    if spec.mode in ("workflow", "bom") and len(sample_rows) >= 2:
        p_key = "workflow_name" if spec.mode == "workflow" else "bom_name"
        r_key = "workflow_revision" if spec.mode == "workflow" else "bom_revision"
        p_col, r_col = mapping.get(p_key), mapping.get(r_key)
        if p_col:
            parent_ids = [
                (str(r.get(p_col, "")).strip(), str(r.get(r_col, "")).strip() if r_col else "")
                for r in sample_rows
                if str(r.get(p_col, "")).strip()
            ]
            if len(parent_ids) >= 2 and len(set(parent_ids)) < len(parent_ids):
                bonus += 0.12
                reasons.append("样本数据存在重复父键，符合多行主子表聚合形态")

    # Numeric quantity check for MfgOrders / BOMs
    qty_key = "qty" if spec.entity_type == "MfgOrders" else ("quantity" if spec.entity_type == "BOMs" else "")
    if qty_key:
        vals = _vals(qty_key)
        if vals:
            numeric_ok = sum(1 for v in vals if re.fullmatch(r"\d+(?:\.\d+)?", v))
            if numeric_ok == len(vals):
                bonus += 0.06
                reasons.append(f"列 '{mapping[qty_key]}' 样本均为正数值")

    # Sequence numeric check for Workflows
    if spec.entity_type == "Workflows":
        seq_vals = _vals("sequence")
        if seq_vals and all(v.isdigit() for v in seq_vals):
            bonus += 0.05
            reasons.append("步骤序号列样本均为整数")

    # Flat models penalized slightly if identical primary keys repeat in sample rows
    if spec.mode == "flat" and len(sample_rows) >= 2 and "name" in mapping:
        name_col = mapping["name"]
        rev_col = mapping.get("revision")
        ids = [
            (str(r.get(name_col, "")).strip(), str(r.get(rev_col, "")).strip() if (spec.revisioned and rev_col) else "")
            for r in sample_rows
            if str(r.get(name_col, "")).strip()
        ]
        if len(ids) >= 2 and len(set(ids)) < len(ids):
            bonus -= 0.10

    return round(bonus, 4), reasons


def detect_sheet_models(
    sheet_name: str,
    columns: list[str],
    sample_rows: list[dict[str, Any]],
    top_k: int = 3,
) -> dict[str, Any]:
    """Score all registered models against a sheet and return ranked candidates."""
    clean_cols = [str(c).strip() for c in columns if str(c).strip() and not str(c).strip().casefold().startswith("unnamed:")]
    candidates: list[dict[str, Any]] = []

    for spec in MODEL_SPECS.values():
        mapping, col_scores = _match_columns(clean_cols, spec)
        if not mapping:
            continue
        req = spec.required_keys
        matched_req = req & mapping.keys()
        missing_req = sorted(req - mapping.keys())
        req_cov = len(matched_req) / len(req) if req else 0.0

        sig = spec.signature_keys
        matched_sig = sig & mapping.keys()
        sig_score = min(0.32, 0.14 * len(matched_sig)) if matched_sig else 0.0

        col_cov = len(mapping) / max(len(clean_cols), 1)
        avg_match_quality = sum(col_scores.values()) / len(col_scores)

        sheet_bonus, sheet_reason = _sheet_name_signal(sheet_name, spec)
        shape_bonus, shape_reasons = _data_shape_signal(spec, mapping, sample_rows)

        # Base weighted score
        score = (
            0.34 * req_cov
            + sig_score
            + 0.14 * col_cov
            + 0.08 * avg_match_quality
            + sheet_bonus
            + shape_bonus
        )

        # Guardrail: generic dictionary models (name/description/notes only) should not dominate
        # when there is neither a sheet-name match nor a model-specific column header (e.g. "产线名称").
        has_specific_col = any(
            _norm(mapping[k]) not in {"name", "名称", "编码", "description", "desc", "描述", "说明", "notes", "remark", "备注"}
            for k in mapping
        )
        if spec.entity_type in _GENERIC_DICTIONARY_MODELS and sheet_bonus == 0.0 and not has_specific_col:
            score = min(score, 0.48)

        # Guardrail: penalize models that match zero signature fields when they rely on them
        if sig and not matched_sig and sheet_bonus == 0.0:
            score -= 0.15

        # Penalize missing required fields strongly so partial matches don't falsely look high-confidence
        if missing_req:
            score -= 0.12 * len(missing_req)

        if spec.entity_type == "Workflows" and {"sequence", "step_name"} <= mapping.keys():
            # Strong route evidence is independent of readiness to import.
            score = max(score, 0.87 if sheet_bonus else 0.74)
        if spec.entity_type in _GENERIC_DICTIONARY_MODELS and not sheet_bonus and len(mapping) == 1 and len(clean_cols) > 2:
            score = min(score, 0.28)
        score = round(max(0.0, min(1.0, score)), 4)

        reasons: list[str] = []
        if sheet_reason:
            reasons.append(sheet_reason)
        if matched_sig:
            reasons.append("命中特征字段：" + "、".join(sorted(matched_sig)))
        reasons.append(f"必填字段覆盖 {len(matched_req)}/{len(req)}（总匹配 {len(mapping)}/{len(clean_cols)} 列）")
        reasons.extend(shape_reasons)

        unmapped = [c for c in clean_cols if c not in set(mapping.values())]
        confidence = "high" if (score >= 0.72 and not missing_req) else ("medium" if score >= 0.45 else "low")

        candidates.append({
            "entity_type": spec.entity_type,
            "display_name": spec.display_name,
            "mode": spec.mode,
            "revisioned": spec.revisioned,
            "dependency_level": spec.dependency_level,
            "score": score,
            "confidence": confidence,
            "reasons": reasons,
            "suggested_mapping": mapping,
            "field_scores": col_scores,
            "unmapped_columns": unmapped,
            "missing_required": missing_req,
        })

    candidates.sort(key=lambda c: (-c["score"], len(c["missing_required"]), c["dependency_level"], c["entity_type"]))
    top = candidates[:top_k]

    if not top or top[0]["score"] < 0.40:
        status = "unrecognized"
        best = None
    else:
        best = top[0]
        second_score = top[1]["score"] if len(top) > 1 else 0.0
        margin = best["score"] - second_score
        if best["confidence"] == "high" and margin >= 0.08:
            status = "matched"
        else:
            status = "ambiguous"

    return {
        "status": status,
        "best_match": best,
        "candidates": top,
    }


def choose_best_header_row(raw_rows: list[list[Any]], sheet_name: str) -> tuple[int, list[str], list[dict[str, Any]], dict[str, Any]]:
    """Probe candidate header rows (0..30) to handle Excel files with title banners."""
    max_probe = min(31, max(0, len(raw_rows)-1))
    best_tuple: tuple[float, int, list[str], list[dict[str, Any]], dict[str, Any]] | None = None

    for header_idx in range(max_probe):
        header_cells = [str(c).strip() if c is not None else "" for c in raw_rows[header_idx]]
        non_empty = [c for c in header_cells if c]
        if len(non_empty) < 1:
            continue
        if header_idx >= 6 and any(re.fullmatch(r"\d+(?:\.\d+)?", c) for c in non_empty):
            continue
        # Deduplicate empty/repeated header cells like pandas does
        cols: list[str] = []
        seen: dict[str, int] = {}
        for i, cell in enumerate(header_cells):
            base = cell or f"Unnamed: {i}"
            count = seen.get(base, 0)
            seen[base] = count + 1
            cols.append(base if count == 0 else f"{base}.{count}")

        sample_dicts: list[dict[str, Any]] = []
        for row in raw_rows[header_idx + 1 : header_idx + 9]:
            vals = [str(v).strip() if v is not None else "" for v in row]
            if not any(vals):
                continue
            padded = vals + [""] * max(0, len(cols) - len(vals))
            sample_dicts.append(dict(zip(cols, padded)))

        detection = detect_sheet_models(sheet_name, cols, sample_dicts)
        top_score = detection["candidates"][0]["score"] if detection["candidates"] else 0.0
        # Slight preference for row 0 when scores are tied
        rank_score = top_score - 0.005 * header_idx - 0.12 * (1 - len(non_empty) / len(header_cells))
        if len(non_empty) == 1 and len(header_cells) > 2:
            # Likely a merged title banner row
            rank_score -= 0.25

        if best_tuple is None or rank_score > best_tuple[0]:
            best_tuple = (rank_score, header_idx, cols, sample_dicts, detection)

    if best_tuple is None:
        return 0, [], [], {"status": "unrecognized", "best_match": None, "candidates": []}
    _, idx, cols, samples, det = best_tuple
    return idx, cols, samples, det
