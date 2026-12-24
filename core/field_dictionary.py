"""SQLite-backed bilingual (ZH + EN) Camstar field dictionary for object detail tables.

Runtime lookups read exclusively from SQLite (cached in memory for O(1) < 0.05ms
access) and NEVER trigger synchronous network or LLM calls during table rendering.

Population sources (lowest to highest precedence for Chinese text):
1. Local `Swagger/**/*.json` property `Annotations` (offline fallback, ~5,900 fields)
2. Live Camstar metadata tables (`CDODefinition` + `CDOFields` + `Labels` + `FieldDefinitions`)
3. Curated built-in MES Chinese+English glossary (`BUILTIN_GLOSSARY`)
4. Offline batch LLM translations & `locked=1` manual overrides in SQLite
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from config import FIELD_DICTIONARY_DB

logger = logging.getLogger("camstar-mcp.field_dict")

ROOT = Path(__file__).resolve().parents[1]
SWAGGER_DIR = ROOT / "Swagger"

_ANNOTATION_RE = re.compile(r"Annotations:\s*(.+)$", re.DOTALL)
_INDEX_RE = re.compile(r"\[\d+\]")
_PART_SUFFIX_RE = re.compile(r"\s*\(\d+/\d+\)$")

# Map MCP detail tool names -> ordered canonical CDO keys to search before '*'
TOOL_TO_CDOS: dict[str, tuple[str, ...]] = {
    "get_mfgorder": ("mfgorder", "mfgorderchanges", "mfgorderentity"),
    "get_mfgorder_details": ("mfgorder", "mfgorderchanges", "mfgorderentity"),
    "get_spec": ("spec", "specchanges", "specentity"),
    "get_spec_details": ("spec", "specchanges", "specentity"),
    "get_operation": ("operation", "operationchanges", "operationentity"),
    "get_operation_details": ("operation", "operationchanges", "operationentity"),
    "get_product": ("product", "productchanges", "productentity"),
    "get_product_details": ("product", "productchanges", "productentity"),
    "get_workflow": ("workflow", "workflowchanges", "workflowentity"),
    "get_bom_details": ("bom", "bomchanges", "bomentity"),
    "get_container_details": ("container", "containerstatusdetails", "containerinfo"),
    "get_resource_details": ("resource", "resourcechanges", "resourceentity"),
    "get_resource_group_details": ("resourcegroup", "resourcegroupchanges"),
    "get_data_collection_details": ("datacollectiondef", "userdatacollectiondef", "datapointcollectiondef"),
    "get_container_level": ("containerlevel", "containerlevelchanges", "containerlevelentity"),
    "get_mfgline": ("mfgline", "mfglinechanges", "mfglineentity"),
    "get_producttype": ("producttype", "producttypechanges", "producttypeentity"),
    "get_uom": ("uom", "uomchanges", "uomentity"),
    "get_nonconformance_report": ("nonconformancereport", "event"),
    "get_quality_object_details": ("qualityobject", "event", "capa"),
    "get_sampling_lot_details": ("samplinglot",),
    "get_component_requirement": ("productmateriallistitem", "bommateriallistitem"),
}

# Core CDO names synced from Camstar metadata tables by scripts/sync_field_dictionary.py
CORE_CAMSTAR_CDOS: tuple[str, ...] = (
    "MfgOrder",
    "MfgOrderChanges",
    "Spec",
    "SpecChanges",
    "Operation",
    "OperationChanges",
    "Product",
    "ProductChanges",
    "Workflow",
    "WorkflowChanges",
    "SpecStep",
    "Path",
    "ReworkPath",
    "BOM",
    "BOMChanges",
    "ProductMaterialListItem",
    "Resource",
    "ResourceChanges",
    "ResourceGroup",
    "Container",
    "ContainerLevel",
    "ContainerLevelChanges",
    "MfgLine",
    "ProductType",
    "UOM",
    "DataCollectionDef",
    "UserDataCollectionDef",
    "DataPointCollectionDef",
    "NonconformanceReport",
    "Event",
    "CAPA",
    "SamplingPlan",
    "SamplingLot",
    "ChangePackage",
    "DocumentSet",
    "MfgOrderTaskList",
)

# Curated high-frequency Opcenter MES Chinese + English glossary.
# Format: (cdo_lower_or_star, field_lower): (label_zh, desc_zh, label_en, desc_en)
BUILTIN_GLOSSARY: dict[tuple[str, str], tuple[str, str, str, str]] = {
    # --- Universal / Common Object Fields ---
    ("*", "name"): ("名称", "当前对象实例的唯一名称", "Name", "Unique name for this instance"),
    ("*", "instanceid"): ("实例 ID", "Camstar 内部 16 位十六进制唯一实例标识", "Instance ID", "Unique 16-character internal Camstar instance identifier"),
    ("*", "revision"): ("版本号", "修订对象的版本标识（如 A、B、1.0）", "Revision", "Revision identifier of this revisioned object"),
    ("*", "isrevofrcd"): ("当前生效版本", "标识该版本是否为当前默认生效版本（Rev of Record）", "Is Rev of Record", "Indicates whether this revision is the current Revision of Record"),
    ("*", "useror"): ("使用生效版本", "引用对象时是否自动解析到当前生效版本", "Use Rev of Record", "Indicates whether to resolve the reference using Revision of Record"),
    ("*", "description"): ("描述", "该对象的业务用途与补充说明", "Description", "Description of this object"),
    ("*", "notes"): ("备注", "附加文字备注信息", "Notes", "Additional free-form notes for this object"),
    ("*", "status"): ("状态", "对象当前生命周期或启用状态", "Status", "Current lifecycle or active status of this object"),
    ("*", "isfrozen"): ("已冻结", "对象是否已冻结（冻结后禁止常规修改）", "Is Frozen", "Indicates whether this object is frozen from editing"),
    ("*", "externallycontrolled"): ("外部系统受控", "标识对象由外部系统（如 ERP）维护，MES 内编辑应受控或限制", "Externally Controlled", "Indicates that this object is controlled externally and edits in MES should be controlled or restricted"),
    ("*", "factory"): ("工厂", "所属工厂建模对象", "Factory", "Factory associated with this object"),
    ("*", "owner"): ("所有者", "负责该对象或容器的业务所有者", "Owner", "Business owner assigned to this object or container"),
    ("*", "changehistory"): ("变更历史", "记录最后修改人、修改时间与锁定状态", "Change History", "Audit history tracking last modification user, date, and lock state"),
    ("*", "lastchangedate"): ("最近修改时间", "对象最后一次保存变更的时间", "Last Change Date", "Timestamp of the most recent change to this object"),
    ("*", "lastchangedategmt"): ("最近修改时间（GMT）", "对象最后一次保存变更的 GMT 标准时间", "Last Change Date (GMT)", "GMT timestamp of the most recent change"),
    ("*", "user"): ("操作用户", "执行操作或维护记录的用户", "User", "User associated with the action or change record"),
    ("*", "attributes"): ("扩展属性", "挂接在该对象上的自定义键值属性集合", "Attributes", "User-defined custom attributes attached to this object"),
    ("*", "filtertags"): ("过滤标签", "用于多厂区/多会话数据隔离的标签", "Filter Tags", "Tags used for session and multi-site data filtering"),
    ("*", "wipmsgdefmgr"): ("在制消息配置", "在制（WIP）提示与拦截消息定义管理器", "WIP Message Manager", "Work-In-Process message definition manager"),
    ("*", "documentset"): ("文档集", "关联的作业指导书、图纸等文档集合", "Document Set", "Document set containing work instructions or specifications"),
    ("*", "priority"): ("优先级", "业务处理或排程优先级别", "Priority", "Priority level for execution or scheduling"),
    ("*", "qty"): ("数量", "主数量", "Qty", "Primary quantity"),
    ("*", "qty2"): ("辅助数量", "第二计量单位对应的辅助数量", "Qty 2", "Secondary quantity associated with UOM2"),
    ("*", "uom"): ("计量单位", "主数量对应的计量单位", "UOM", "Primary Unit of Measure"),
    ("*", "uom2"): ("辅助计量单位", "辅助数量对应的计量单位", "UOM 2", "Secondary Unit of Measure"),
    ("*", "product"): ("产品", "关联的产品主数据及版本", "Product", "Associated Product definition and revision"),
    ("*", "producttype"): ("产品类型", "产品分类归属", "Product Type", "Classification category of the product"),
    ("*", "workflow"): ("工艺路线", "定义生产加工步骤与流转路径的工艺路线", "Workflow", "Manufacturing workflow defining steps and paths"),
    ("*", "spec"): ("工艺规范", "工步执行所遵循的工艺规范（Spec）及版本", "Spec", "Manufacturing specification governing step execution"),
    ("*", "operation"): ("工序", "工艺规范对应的生产工序", "Operation", "Manufacturing operation associated with the specification"),
    ("*", "bom"): ("物料清单（BOM）", "生产该产品或工单所需的物料清单及版本", "BOM", "Bill of Materials specifying required components"),
    ("*", "mfgline"): ("生产线", "关联的生产线建模对象", "Mfg Line", "Manufacturing line assigned to this object"),
    ("*", "resource"): ("设备资源", "执行生产或检验的具体设备资源", "Resource", "Equipment or resource used for execution"),
    ("*", "resourcegroup"): ("设备组", "允许执行本工步或作业的设备资源集合", "Resource Group", "Group of eligible equipment resources"),
    ("*", "workcenter"): ("工作中心", "归属的生产工作中心", "Work Center", "Work center grouping related operations or resources"),
    ("*", "datacollectiondef"): ("数据采集定义", "执行采集时填写的参数项与规格限定义", "Data Collection Def", "Data collection parameter and limit definition"),
    ("*", "txnmap"): ("事务采集映射", "各生产事务触发的数据采集配置映射", "Transaction Map", "Mapping of shopfloor transactions to data collection definitions"),
    ("*", "esigtxnmap"): ("电子签名映射", "各生产事务触发的电子签名要求配置", "ESig Transaction Map", "Mapping of shopfloor transactions to electronic signature requirements"),
    ("*", "labeltxnmap"): ("标签打印映射", "各生产事务触发的条码/标签打印配置", "Label Transaction Map", "Mapping of shopfloor transactions to printer label definitions"),
    ("*", "schedulingdetail"): ("排程明细", "工步或对象的周期时间、换型与排程参数", "Scheduling Detail", "Cycle time, setup, and scheduling parameters"),
    ("*", "materiallist"): ("物料清单明细", "BOM 或工单下逐项用料需求列表", "Material List", "Line items detailing required components and quantities"),
    ("*", "containers"): ("关联容器列表", "隶属于该对象的全部在制/历史容器集合", "Containers", "List of containers associated with this object"),
    ("*", "steps"): ("工艺步骤", "工艺路线中包含的各个工步节点", "Steps", "Steps defined within the workflow"),
    ("*", "paths"): ("流转路径", "工步之间的正常工艺流转路径", "Paths", "Standard routing paths between workflow steps"),
    ("*", "reworkpaths"): ("返工路径", "不良或返修时可跳转的返工路径", "Rework Paths", "Rework paths available for nonconforming material"),
    ("*", "allowmove"): ("允许移动", "是否允许处于该层级或状态的容器执行过站移动", "Allow Move", "Indicates whether containers are permitted to move"),
    ("*", "allowoverrides"): ("允许超规放行", "是否允许在满足权限时覆盖默认约束", "Allow Overrides", "Indicates whether overrides are permitted"),
    ("*", "allowreprocess"): ("允许重复加工", "是否允许容器在同一工艺规范下重复加工", "Allow Reprocess", "Indicates whether reprocessing at this specification is allowed"),
    ("*", "active"): ("有效/在制", "标识记录或容器当前处于活动状态", "Active", "Indicates whether the record or container is currently active"),
    ("*", "inprocess"): ("加工中（已进站）", "标识容器当前已进站正在加工", "In Process", "Indicates whether the container is currently moved in and in process"),
    ("*", "onhold"): ("挂起状态", "标识对象或容器当前处于质量/业务挂起状态", "On Hold", "Indicates whether the object or container is currently on hold"),
    ("*", "holdreason"): ("挂起原因", "导致对象或容器挂起的原因码", "Hold Reason", "Reason code explaining why the object or container is on hold"),
    ("*", "startreason"): ("开工原因", "创建/开工容器时记录的原因码", "Start Reason", "Reason code recorded when starting a container"),
    ("*", "level"): ("容器层级", "容器所属包装或追溯层级（如单品、批次、箱）", "Container Level", "Container level defining tracking hierarchy"),
    ("*", "parent"): ("父级对象", "当前记录所属的上级父对象引用", "Parent", "Reference to the parent object containing this record"),
    ("*", "sequence"): ("序号", "顺序编号或排列位置", "Sequence", "Ordering sequence number"),
    ("*", "createdate"): ("创建时间", "记录创建日期时间", "Create Date", "Date and time when the record was created"),
    ("*", "releasedate"): ("下达日期", "工单或对象的正式下达日期", "Release Date", "Date when the order or object was released"),
    ("*", "plannedstartdate"): ("计划开工日期", "预计开始生产的计划日期", "Planned Start Date", "Indicates the planned start date"),
    ("*", "plannedcompletiondate"): ("计划完工日期", "预计完成生产的计划日期", "Planned Completion Date", "Indicates the planned completion date"),
    ("*", "actualstartdate"): ("实际开工日期", "实际首次开工投入生产的日期", "Actual Start Date", "Actual date production started"),
    ("*", "actualcompletiondate"): ("实际完工日期", "实际完成生产的日期", "Actual Completion Date", "Actual date production completed"),
    ("*", "productioncompletiondate"): ("生产完工日期", "生产阶段完工日期", "Production Completion Date", "Date when production was completed"),
    ("*", "reportingdate"): ("上报日期", "面向报表统计的归属日期", "Reporting Date", "Date used for production reporting"),
    # --- MfgOrder Specific ---
    ("mfgorder", "name"): ("工单编号", "生产工单的唯一名称编号", "Mfg Order Name", "Unique name for this Manufacturing Order"),
    ("mfgorder", "qty"): ("工单计划数量", "完成本生产工单最终需产出的目标数量", "Order Qty", "Identifies the final quantity to be produced to fulfill this Manufacturing Order"),
    ("mfgorder", "orderstatus"): ("工单状态", "ERP/MES 生产工单状态（如 Released、In Process、Completed、Closed）", "Order Status", "Production Order status (e.g., Released, Completed, In Process, Closed, Cancelled)"),
    ("mfgorder", "ordertype"): ("工单类型", "生产工单业务分类（如量产、试产、返工单）", "Order Type", "Type classification of the Manufacturing Order"),
    ("mfgorder", "containers"): ("工单关联容器", "归属于本生产工单的全部容器列表", "Containers", "List of all Containers associated with this Manufacturing Order"),
    ("mfgorder", "es_continueonfail"): ("不良继续沿主路径流转", "电子制造设置：不良容器不走返工路径，始终沿工艺路线默认路径继续流转", "Continue On Fail", "Failing containers never move down a rework path and instead always move along the default workflow path"),
    ("mfgorder", "isbypassschedulingvalidation"): ("跳过排程校验", "为「是」时跳过可能抛出报错的排程约束校验", "Bypass Scheduling Validation", "If true, will not perform scheduling validation that may throw an error"),
    ("mfgorder", "iskittingorder"): ("齐套工单标识", "标识该工单是否为备料齐套工单（Kitting Order）", "Kitting Order", "Indicates whether this is a Kitting Order"),
    ("mfgorder", "erporder"): ("ERP 订单号", "关联的上游 ERP 生产订单号", "ERP Order", "Associated upstream ERP production order reference"),
    ("mfgorder", "erproute"): ("ERP 工艺路线", "关联的 ERP 工艺路线对象", "ERP Route", "Associated ERP routing definition"),
    ("mfgorder", "customer"): ("客户", "该生产工单对应的客户信息", "Customer", "Customer associated with this Manufacturing Order"),
    ("mfgorder", "po"): ("采购订单号（PO）", "关联的客户采购订单编号", "PO", "Associated Purchase Order number"),
    ("mfgorder", "project"): ("项目号", "关联的项目标识", "Project", "Project identifier associated with this order"),
    ("mfgorder", "billofprocess"): ("工艺过程清单（BOP）", "关联的工艺过程清单定义", "Bill of Process", "Associated Bill of Process definition"),
    ("mfgorder", "mfgorderprocedure"): ("工单电子作业规程", "绑定在工单上的电子作业规程", "Mfg Order Procedure", "Electronic procedure assigned to this Manufacturing Order"),
    ("mfgorder", "mfgordertasklist"): ("工单任务清单", "绑定在工单上的生产任务清单", "Mfg Order Task List", "Task list assigned to this Manufacturing Order"),
    ("mfgorder", "productionprocess"): ("生产过程", "关联的主生产过程定义", "Production Process", "Production process assigned to this order"),
    ("mfgorder", "preproductionprocess"): ("产前准备过程", "生产前执行的前置工艺过程", "Pre-Production Process", "Process executed prior to main production"),
    ("mfgorder", "postproductionprocess"): ("产后处理过程", "生产后执行的后置工艺过程", "Post-Production Process", "Process executed after main production"),
    ("mfgorder", "schedulingaccessrule"): ("排程访问规则", "控制该工单排程可见性与修改权限的规则", "Scheduling Access Rule", "Rule controlling scheduling access for this order"),
    ("mfgorder", "plannedstartdate"): ("计划开工日期", "本工单的计划开始生产日期", "Planned Start Date", "Indicates the planned start date for this order"),
    ("mfgorder", "plannedcompletiondate"): ("计划完工日期", "本工单的计划完成生产日期", "Planned Completion Date", "Indicates the planned completion date for this order"),
    # --- Electronics Suite (ES_*) common fields ---
    ("*", "es_continueonfail"): ("不良继续沿主路径流转", "不良容器不进入返工路径，继续沿工艺路线默认路径流转", "Continue On Fail", "Failing containers continue along the default workflow path instead of a rework path"),
    ("*", "es_snentrydefaultmode"): ("序列号默认录入模式", "电子制造扫码/序列号默认输入方式", "SN Entry Default Mode", "Default serial number entry mode"),
    ("*", "es_maxreworkcount"): ("最大返工次数", "允许容器进入返工的最大次数上限", "Max Rework Count", "Maximum number of rework cycles permitted"),
    # --- Spec / Operation / Product / BOM / Resource ---
    ("spec", "name"): ("工艺规范名称", "工艺规范（Spec）的唯一名称", "Spec Name", "Unique name for this Specification"),
    ("spec", "setup"): ("换型/准备配置", "该工步所需的设备换型或产前准备定义", "Setup", "Setup definition required at this specification"),
    ("spec", "electronicprocedure"): ("电子作业指导（EProc）", "该工步需执行的电子作业步骤集合", "Electronic Procedure", "Electronic procedure executed at this specification"),
    ("spec", "samplingplan"): ("抽检计划", "该工步绑定的质量抽样检验计划", "Sampling Plan", "Sampling plan bound to this specification"),
    ("spec", "trainingreqgroup"): ("培训资质要求组", "操作员执行本工步所需的上岗培训资质组", "Training Req Group", "Training requirement group required for operators"),
    ("spec", "billofprocessassignments"): ("工艺过程分配", "挂接在该规范上的工艺过程覆盖配置", "Bill of Process Assignments", "Bill of Process overrides assigned to this specification"),
    ("product", "name"): ("产品编码", "产品主数据的唯一名称编码", "Product Name", "Unique name for this Product"),
    ("product", "stdstartqty"): ("标准开工数量", "该产品默认单次开工的标准数量", "Std Start Qty", "Standard starting quantity for this product"),
    ("product", "stdstartuom"): ("标准开工单位", "标准开工数量对应的计量单位", "Std Start UOM", "Unit of measure for standard starting quantity"),
    ("product", "productfamily"): ("产品族", "产品所属的产品系列或产品族", "Product Family", "Product family grouping related products"),
    ("product", "customerproductnumber"): ("客户料号", "客户侧对应的产品物料编号", "Customer Product Number", "Customer's part number for this product"),
    ("operation", "name"): ("工序名称", "生产工序的唯一名称", "Operation Name", "Unique name for this Operation"),
    ("operation", "inqueue"): ("允许排队", "是否启用进站前排队状态统计", "In Queue", "Indicates whether queue tracking is enabled"),
    ("operation", "usequeue"): ("启用队列", "是否要求容器在本工序经过队列管理", "Use Queue", "Indicates whether containers use queue processing at this operation"),
    ("operation", "rejectreasons"): ("不良拒收原因组", "本工序允许选用的不良/拒收原因码组", "Reject Reasons", "Reason code group for rejections at this operation"),
    ("operation", "reworkreasons"): ("返工原因组", "本工序允许选用的返工原因码组", "Rework Reasons", "Reason code group for rework at this operation"),
    ("resource", "name"): ("设备名称", "设备资源的唯一名称", "Resource Name", "Unique name for this Resource"),
    ("resource", "resourcetype"): ("设备类型", "设备的工艺或资产分类", "Resource Type", "Classification type of the resource"),
    ("resource", "resourcefamily"): ("设备族", "具有相同能力或维保规则的设备族", "Resource Family", "Family grouping similar resources"),
    ("resource", "productionstatus"): ("当前设备状态", "设备当前的运行/停机/保养状态码", "Production Status", "Current operational status code of the resource"),
    ("resource", "maintenancereqs"): ("保养要求", "关联到该设备的周期或吞吐保养计划", "Maintenance Reqs", "Maintenance requirements assigned to this resource"),
    ("containerlevel", "name"): ("容器层级名称", "容器层级的唯一名称", "Container Level Name", "Unique name for this Container Level"),
    ("containerlevel", "numberingrule"): ("编号规则", "该层级自动生成容器编号的编码规则", "Numbering Rule", "Auto-numbering rule assigned to this container level"),
    ("containerlevel", "isunique"): ("名称全局唯一", "该层级下的容器名称是否要求全局唯一", "Is Unique", "Indicates whether container names at this level must be globally unique"),
    ("bom", "name"): ("BOM 编码", "物料清单的唯一名称编码", "BOM Name", "Unique name for this Bill of Materials"),
    ("*", "qtyrequired"): ("需求用量", "单件或单位产出所需的物料标准用量", "Qty Required", "Standard component quantity required"),
    ("*", "issuecontrol"): ("投料控制方式", "物料发料/扣料方式（如序列号、批次、散料、倒冲）", "Issue Control", "Component issue control mode (serialized, lot, bulk, backflush)"),
    ("*", "allowoverconsumption"): ("允许超领", "是否允许实际投料数量大于标准需求用量", "Allow Overconsumption", "Indicates whether issuing more than required quantity is permitted"),
    ("*", "allowunderconsumption"): ("允许欠领", "是否允许实际投料数量小于标准需求用量", "Allow Underconsumption", "Indicates whether issuing less than required quantity is permitted"),
    ("*", "effectivefromdate"): ("生效起始时间", "配置或物料项开始生效的日期时间", "Effective From Date", "Date and time when this item becomes effective"),
    ("*", "effectivethrudate"): ("生效截止时间", "配置或物料项失效截止的日期时间", "Effective Thru Date", "Date and time after which this item is no longer effective"),
    ("*", "specstep"): ("工艺步骤", "关联的工艺路线步骤引用", "Spec Step", "Workflow specification step reference"),
}


@dataclass(frozen=True)
class FieldInfo:
    field_name: str
    label_zh: str = ""
    label_en: str = ""
    desc_zh: str = ""
    desc_en: str = ""
    source: str = ""

    def format_name_cell(self) -> str:
        """Render bilingual field name: Chinese on top, English below."""
        zh = self.label_zh.strip()
        en = self.label_en.strip()
        if zh and en and zh.casefold() != en.casefold():
            return f"{zh}\n{en}"
        return zh or en

    def format_desc_cell(self) -> str:
        """Render bilingual field description: Chinese on top, English below."""
        zh = self.desc_zh.strip()
        en = self.desc_en.strip()
        if zh and en and zh.casefold() != en.casefold():
            return f"{zh}\n{en}"
        return zh or en


def _clean_doc_text(raw: str) -> str:
    if not raw:
        return ""
    text = raw.strip()
    m = _ANNOTATION_RE.search(text)
    if m:
        text = m.group(1).strip()
    text = re.sub(r"\s+", " ", text).strip()
    return text[:400]


def _humanize_camel(field_name: str) -> str:
    """Convert `ES_ContinueOnFail` or `isKittingOrder` to readable fallback English label."""
    if not field_name:
        return ""
    cleaned = field_name.strip()
    cleaned = re.sub(r"^(?:ES_|es_|is(?=[A-Z]))", "", cleaned)
    cleaned = cleaned.replace("_", " ")
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", cleaned)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    return re.sub(r"\s+", " ", spaced).strip()


def _schema_to_cdo_key(schema_name: str) -> str:
    low = schema_name.strip().lower()
    for suffix in ("entity", "changes", "detail", "details"):
        if low.endswith(suffix) and len(low) > len(suffix) + 1:
            return low[: -len(suffix)]
    return low


class FieldDictionaryStore:
    """SQLite-persisted, memory-cached bilingual field dictionary."""

    def __init__(self, path: str | Path = FIELD_DICTIONARY_DB):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._ready = False
        self._cache: dict[tuple[str, str], FieldInfo] | None = None

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            if not self._ready:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS field_metadata (
                        cdo_name TEXT NOT NULL,
                        field_name TEXT NOT NULL,
                        display_field TEXT NOT NULL DEFAULT '',
                        label_en TEXT NOT NULL DEFAULT '',
                        desc_en TEXT NOT NULL DEFAULT '',
                        label_zh TEXT NOT NULL DEFAULT '',
                        desc_zh TEXT NOT NULL DEFAULT '',
                        cdo_def_id INTEGER,
                        source TEXT NOT NULL DEFAULT 'builtin',
                        locked INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (cdo_name, field_name)
                    );
                    CREATE INDEX IF NOT EXISTS idx_field_metadata_field
                        ON field_metadata(field_name);
                    CREATE TABLE IF NOT EXISTS dictionary_sync_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    """
                )
                self._ready = True
            yield conn
            conn.commit()
        finally:
            conn.close()

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = None

    def upsert_entries(self, entries: list[dict[str, Any]], *, preserve_locked: bool = True) -> int:
        """Batch upsert field metadata rows into SQLite."""
        if not entries:
            return 0
        now = time.time()
        written = 0
        with self._lock:
            with self._db() as conn:
                for item in entries:
                    cdo_name = str(item.get("cdo_name") or "*").strip().lower()
                    field_name = str(item.get("field_name") or "").strip().lower()
                    if not field_name:
                        continue
                    display_field = str(item.get("display_field") or item.get("field_name") or "").strip()
                    label_en = str(item.get("label_en") or "").strip()[:200]
                    desc_en = str(item.get("desc_en") or "").strip()[:400]
                    label_zh = str(item.get("label_zh") or "").strip()[:200]
                    desc_zh = str(item.get("desc_zh") or "").strip()[:400]
                    cdo_def_id = item.get("cdo_def_id")
                    source = str(item.get("source") or "builtin").strip()[:40]
                    locked = 1 if item.get("locked") else 0

                    existing = conn.execute(
                        "SELECT label_en, desc_en, label_zh, desc_zh, source, locked, cdo_def_id, display_field "
                        "FROM field_metadata WHERE cdo_name=? AND field_name=?",
                        (cdo_name, field_name),
                    ).fetchone()
                    if existing is not None:
                        if preserve_locked and existing["locked"] and not locked:
                            # Keep locked Chinese labels/descriptions; still enrich missing EN metadata.
                            label_zh = existing["label_zh"] or label_zh
                            desc_zh = existing["desc_zh"] or desc_zh
                            locked = 1
                            source = existing["source"]
                        else:
                            label_zh = label_zh or existing["label_zh"]
                            desc_zh = desc_zh or existing["desc_zh"]
                        label_en = label_en or existing["label_en"]
                        desc_en = desc_en or existing["desc_en"]
                        display_field = display_field or existing["display_field"]
                        cdo_def_id = cdo_def_id if cdo_def_id is not None else existing["cdo_def_id"]

                    conn.execute(
                        """
                        INSERT INTO field_metadata
                            (cdo_name, field_name, display_field, label_en, desc_en, label_zh, desc_zh,
                             cdo_def_id, source, locked, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(cdo_name, field_name) DO UPDATE SET
                            display_field = excluded.display_field,
                            label_en = excluded.label_en,
                            desc_en = excluded.desc_en,
                            label_zh = excluded.label_zh,
                            desc_zh = excluded.desc_zh,
                            cdo_def_id = excluded.cdo_def_id,
                            source = excluded.source,
                            locked = excluded.locked,
                            updated_at = excluded.updated_at
                        """,
                        (
                            cdo_name,
                            field_name,
                            display_field,
                            label_en,
                            desc_en,
                            label_zh,
                            desc_zh,
                            cdo_def_id,
                            source,
                            locked,
                            now,
                        ),
                    )
                    written += 1
            self._cache = None
        return written

    def seed_offline_defaults(self, *, include_swagger: bool = True) -> int:
        """Seed SQLite from built-in curated MES glossary and local Swagger files (zero network)."""
        rows: list[dict[str, Any]] = []
        if include_swagger and SWAGGER_DIR.is_dir():
            for path in sorted(SWAGGER_DIR.rglob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                for schema_name, schema in (data.get("components", {}).get("schemas", {}) or {}).items():
                    if not isinstance(schema, dict):
                        continue
                    cdo_key = _schema_to_cdo_key(schema_name)
                    for prop_name, prop_def in (schema.get("properties") or {}).items():
                        if not isinstance(prop_def, dict):
                            continue
                        raw_desc = prop_def.get("description") or ""
                        clean_desc = _clean_doc_text(raw_desc)
                        if not clean_desc:
                            continue
                        rows.append(
                            {
                                "cdo_name": cdo_key,
                                "field_name": prop_name,
                                "display_field": prop_name,
                                "label_en": _humanize_camel(prop_name),
                                "desc_en": clean_desc,
                                "source": "swagger",
                            }
                        )
        # Curated built-in Chinese+English glossary applied on top (higher priority than raw Swagger)
        for (cdo_key, field_key), (l_zh, d_zh, l_en, d_en) in BUILTIN_GLOSSARY.items():
            rows.append(
                {
                    "cdo_name": cdo_key,
                    "field_name": field_key,
                    "display_field": field_key,
                    "label_zh": l_zh,
                    "desc_zh": d_zh,
                    "label_en": l_en,
                    "desc_en": d_en,
                    "source": "builtin",
                }
            )
        count = self.upsert_entries(rows)
        with self._lock:
            with self._db() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO dictionary_sync_meta(key, value, updated_at) VALUES (?, ?, ?)",
                    ("offline_seeded", str(count), time.time()),
                )
        return count

    def _ensure_loaded(self) -> dict[tuple[str, str], FieldInfo]:
        with self._lock:
            if self._cache is not None:
                return self._cache
            with self._db() as conn:
                row_count = conn.execute("SELECT COUNT(1) FROM field_metadata").fetchone()[0]
        if row_count == 0:
            self.seed_offline_defaults(include_swagger=True)
        with self._lock:
            if self._cache is not None:
                return self._cache
            loaded: dict[tuple[str, str], FieldInfo] = {}
            with self._db() as conn:
                for row in conn.execute(
                    "SELECT cdo_name, field_name, label_zh, label_en, desc_zh, desc_en, source FROM field_metadata"
                ):
                    loaded[(row["cdo_name"], row["field_name"])] = FieldInfo(
                        field_name=row["field_name"],
                        label_zh=row["label_zh"],
                        label_en=row["label_en"],
                        desc_zh=row["desc_zh"],
                        desc_en=row["desc_en"],
                        source=row["source"],
                    )
            self._cache = loaded
            return self._cache

    def stats(self) -> dict[str, int]:
        cache = self._ensure_loaded()
        total = len(cache)
        with_zh = sum(1 for v in cache.values() if v.label_zh or v.desc_zh)
        with_en = sum(1 for v in cache.values() if v.label_en or v.desc_en)
        cdos = len({cdo for cdo, _ in cache})
        return {"total_entries": total, "with_zh": with_zh, "with_en": with_en, "cdo_count": cdos}

    def list_untranslated(self, *, limit: int = 500, cdo_names: set[str] | None = None) -> list[dict[str, str]]:
        """Return entries that have English label/description but missing Chinese translation."""
        self._ensure_loaded()
        with self._lock:
            with self._db() as conn:
                rows = conn.execute(
                    """
                    SELECT cdo_name, field_name, display_field, label_en, desc_en, label_zh, desc_zh
                    FROM field_metadata
                    WHERE (label_en != '' OR desc_en != '')
                      AND (label_zh = '' OR (desc_en != '' AND desc_zh = ''))
                    ORDER BY CASE WHEN cdo_name = '*' THEN 0 ELSE 1 END, cdo_name, field_name
                    LIMIT ?
                    """,
                    (limit * 4 if cdo_names else limit,),
                ).fetchall()
        out = []
        for r in rows:
            if cdo_names and r["cdo_name"] not in cdo_names:
                continue
            out.append(dict(r))
            if len(out) >= limit:
                break
        return out

    def lookup(self, tool_or_cdo: str, field_path: str) -> FieldInfo | None:
        """Fast O(1) memory-cached lookup for a field path (handles nested `A.B` and `A[1].B`)."""
        cache = self._ensure_loaded()
        clean_path = _PART_SUFFIX_RE.sub("", (field_path or "").strip())
        if not clean_path or clean_path.startswith("@odata."):
            return None

        cdo_candidates: list[str] = []
        tool_key = (tool_or_cdo or "").strip().lower()
        if tool_key in TOOL_TO_CDOS:
            cdo_candidates.extend(TOOL_TO_CDOS[tool_key])
        elif tool_key:
            cdo_candidates.append(_schema_to_cdo_key(tool_key))

        # Parse segments: e.g. "MaterialList[1].Product.Name" -> ["materiallist", "product", "name"]
        segments = [_INDEX_RE.sub("", seg).strip().lower() for seg in clean_path.split(".") if seg.strip()]
        if not segments:
            return None
        leaf = segments[-1]
        parent_seg = segments[-2] if len(segments) >= 2 else ""

        search_cdos: list[str] = []
        if parent_seg:
            search_cdos.append(parent_seg)
        search_cdos.extend(cdo_candidates)
        search_cdos.append("*")

        best_specific: FieldInfo | None = None
        best_global: FieldInfo | None = None

        for cdo in dict.fromkeys(search_cdos):
            hit = cache.get((cdo, leaf))
            if hit is not None:
                if cdo == "*":
                    best_global = hit
                elif best_specific is None:
                    best_specific = hit
                    if hit.label_zh and (hit.desc_zh or not hit.desc_en):
                        break

        if best_specific and best_global:
            # Merge: keep CDO-specific EN/ZH where present, supplement missing ZH/EN from global '*'
            return FieldInfo(
                field_name=leaf,
                label_zh=best_specific.label_zh or best_global.label_zh,
                label_en=best_specific.label_en or best_global.label_en,
                desc_zh=best_specific.desc_zh or best_global.desc_zh,
                desc_en=best_specific.desc_en or best_global.desc_en,
                source=best_specific.source,
            )
        if best_specific:
            return best_specific
        if best_global:
            return best_global

        # Cross-CDO fallback: if another CDO defined the exact same field name (preferring one with ZH)
        fallback: FieldInfo | None = None
        for (_, f_name), info in cache.items():
            if f_name == leaf:
                if info.label_zh and info.desc_zh:
                    return info
                if fallback is None or (info.desc_en and not fallback.desc_en):
                    fallback = info
        return fallback


STORE = FieldDictionaryStore(FIELD_DICTIONARY_DB)


def lookup_field(tool_or_cdo: str, field_path: str) -> FieldInfo | None:
    """Module-level fast lookup helper using the default SQLite store."""
    return STORE.lookup(tool_or_cdo, field_path)
