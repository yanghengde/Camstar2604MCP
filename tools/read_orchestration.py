"""MCP entry points for shared read contracts and deterministic query graphs."""
import json
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from tools import mcp
from tools.modeling_details import raw_json
from core import read_catalog as catalog, read_plan, schema_cognition
from core.mcp_directory import external_definition, http_profile, listed_in_profile


class ActiveOrderParameters(BaseModel):
    scope: Literal["wip"] = Field(description="按实际在制容器关联活动工单。")
    model_config = ConfigDict(extra='forbid', strict=True)


class ProductWipParameters(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    product_name: str = Field(min_length=1, max_length=100,
        description='明确产品名称（ProductName），例如 WM-900A。')
    product_revision: str | None = Field(default=None, min_length=1, max_length=100,
        description='可选产品版本；省略时覆盖该产品全部版本。')
    include_closed: bool = Field(default=False,
        description='是否包含已关闭或已完工容器；默认false仅查活动且未完工在制容器。')
    timezone: str = Field(default='Asia/Shanghai', min_length=1, max_length=100,
        description='结果显示的IANA时区；GMT原值始终保留。')
    preview_limit: int = Field(default=20, ge=1, le=50,
        description='直接返回给模型的预览行数（1..50）。')


class OrderDatesParameters(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    order_names: list[str] = Field(min_length=1, max_length=20,
        description='本次明确的工单名列表；包含已关闭容器，无需先查询schema。')
    timezone: str = Field(default='Asia/Shanghai', min_length=1, max_length=100,
        description='结果显示的IANA时区；GMT原值始终保留。')


class StepExecutionHistoryParameters(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    step_name: str = Field(min_length=1, max_length=100,
        description='明确工步名称（WorkflowStepName），例如 010-CELL-INSP。')
    workflow_name: str | None = Field(default=None, min_length=1, max_length=100,
        description='可选工艺路线名称，用于在多条路线存在同名工步时限定范围。')
    txn_types: list[str] | None = Field(default=None, min_length=1, max_length=20,
        description='可选事务类型筛选列表，例如 ["Start", "MoveIn", "MoveStd"]。')
    start_gmt: str | None = Field(default=None, min_length=1, max_length=64,
        description='可选起始GMT时间（含），例如 2026-10-01 或 2026-10-01T00:00:00。')
    end_gmt: str | None = Field(default=None, min_length=1, max_length=64,
        description='可选结束GMT时间（含），例如 2026-10-31T23:59:59。')
    include_reversed: bool = Field(default=False,
        description='是否包含已冲销历史记录；默认false仅统计未冲销记录（ReversalStatus=1）。')
    view: Literal['containers', 'transactions'] = Field(default='containers',
        description='明细视图：containers按容器去重汇总（默认），transactions按时间倒序展示事务流水。')
    timezone: str = Field(default='Asia/Shanghai', min_length=1, max_length=100,
        description='结果显示的IANA时区；GMT原值始终保留。')
    preview_limit: int = Field(default=20, ge=1, le=50,
        description='直接返回给模型的预览行数（1..50）；完整明细最多2000行会自动附带在页面分页表格卡片中。')


def legacy_rank(descriptions, query):
    """Pre-MCP-06 read search retained for native callers and paired evaluation."""
    from core.tool_catalog import TOOL_POLICIES
    terms = set(re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]{1,}', query.lower()))
    aliases = {'工单': 'mfgorder order', '日期': 'date time 日期', '开工': 'start 日期',
               '容器': 'container', '产品': 'product', '工艺': 'workflow process',
               '历史': 'history', '设备': 'resource', '汇总': 'summary', '吞吐': 'throughput'}
    for word, expanded in aliases.items():
        if word in query:
            terms.update(expanded.split())
    ranked = []
    for name, description in descriptions.items():
        policy = TOOL_POLICIES.get(name)
        if not policy or policy.effect != 'read':
            continue
        text = (name + ' ' + (description or '')).lower()
        score = sum((5 if term in name.lower() else 1) for term in terms if term in text)
        if score:
            ranked.append((score, name))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [name for _, name in ranked]


@mcp.tool
async def search_camstar_read_tools(query: str, limit: int = 5) -> str:
    """搜索已注册只读工具，跨业务组发现工具和真实参数，无MES请求。
    返回的orchestration_allowed表示能否纳入execute_camstar_read_plan；read策略不自动授权批量。
    工单日期优先run_camstar_read_template(template=order_dates)，不逐次猜SQL列名。
    """
    try:
        if not isinstance(query, str) or not query.strip() or len(query) > 200 or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('query为1..200字符，limit=1..10。')
        registered = {tool.name: tool for tool in await mcp.list_tools()}
        matches = []
        if http_profile.get() == "standard":
            from core.mcp_discovery import rank
            matches = [registered[n] for n in rank(registered, query)[:limit]]
        if not matches:
            # Retain searches for technical vocabulary found only in protocol notes.
            names = legacy_rank({n: t.description for n, t in registered.items()}, query)
            matches = [registered[n] for n in names[:limit]]
        return raw_json({'complete': True, 'source': 'live MCP registry + explicit read policies',
            'tools': [{'name': t.name, 'description': t.description, 'input_schema': t.parameters,
                       'orchestration_allowed': t.name in catalog.READ_TOOLS} for t in matches],
            'templates': ['order_dates', 'step_execution_history', 'active_order_progress', 'product_wip_progress'], 'mes_write_performed': False})
    except (ValueError, TypeError) as exc:
        return raw_json({'complete': False, 'error': str(exc), 'mes_write_performed': False})


@mcp.tool
async def get_camstar_read_metadata(kind: Literal['overview', 'dataset', 'entity', 'tool', 'schema'] = 'overview',
        name: str = '', refresh: bool = False) -> str:
    """共享只读契约目录：overview列出数据集/审核工具/模板/业务口径与全表索引状态，无MES调用；
    dataset读取已审核物理表的现场列名/类型；entity读指定Modeling实体现场Swagger；
    tool返回指定已注册只读工具真实参数；schema基于本地Designer全表认知索引按精确表名或业务关键词
    召回相关表、列、JOIN路径、枚举、业务口径护栏与官方SQL参考（用于跨表长尾查询或直接生成准确SQL）。
    只缓存元数据6小时，按环境隔离，refresh强制刷新。元数据失败不回退过期副本，不缓存生产结果，不含凭据。
    API字段与SQL字段是两个命名空间。
    """
    try:
        if kind == 'overview':
            result = {'datasets': {key: {'table': v['table'], 'reviewed_fields': v['fields']}
                       for key, v in catalog.DATASETS.items()},
                      'entities': sorted(catalog.ENTITIES),
                      'orchestration_tools': sorted(n for n in catalog.READ_TOOLS
                                                    if listed_in_profile(n, http_profile.get())),
                      'templates': {
                          'active_order_progress': {'parameters': ['scope=wip'],
                              'scope': '按活动且未完工容器关联未完工工单，统计各工步容器数。'},
                          'product_wip_progress': {'parameters': ['product_name', 'product_revision', 'include_closed', 'timezone', 'preview_limit'],
                              'scope': '按产品名称/可选版本在数据库侧聚合在制或全部关联容器数、冻结数、工单与工步分布，并输出预览明细'},
                          'order_dates': {'parameters': ['order_names', 'timezone'],
                              'scope': '工单计划/原生生产日期 + 全部当前关联容器最早FactoryStartDateGMT，含关闭容器'},
                          'step_execution_history': {'parameters': ['step_name', 'workflow_name', 'txn_types', 'start_gmt', 'end_gmt', 'include_reversed', 'view', 'timezone', 'preview_limit'],
                              'scope': '按工步名数据库侧聚合统计去重容器数、总执行次数、事务类型分布，并输出预览与页面分页/导出明细表（最多2000行）'},
                      },
                      'semantics': catalog.SEMANTICS,
                      'schema_cognition': schema_cognition.index_status(),
                      'plan_schema': read_plan.PLAN_SCHEMA,
                      'source': 'reviewed read definitions; availability verified on dataset/entity use'}
        elif kind == 'dataset':
            result = await catalog.dataset_metadata(name, refresh)
        elif kind == 'entity':
            result = await catalog.entity_metadata(name, refresh)
        elif kind == 'schema':
            if refresh:
                schema_cognition.clear_cache()
            result = schema_cognition.search_schema_subgraph(name) if name.strip() else schema_cognition.index_status()
        else:
            from core.tool_catalog import TOOL_POLICIES
            policy = TOOL_POLICIES.get(name)
            matches = [t for t in await mcp.list_tools() if t.name == name]
            if not matches and not listed_in_profile(name, http_profile.get()):
                legacy = external_definition(await mcp.get_tool(name))
                if legacy is not None:
                    matches.append(legacy)
            if not policy or policy.effect != 'read' or len(matches) != 1:
                raise ValueError('未找到明确注册的只读工具。')
            tool = matches[0]
            result = {'name': name, 'description': tool.description, 'input_schema': tool.parameters,
                      'orchestration_allowed': name in catalog.READ_TOOLS}
            if name in catalog.DETAIL_TARGETS.values():
                result['orchestration_requirement'] = '显式指定 view=summary 或关联视图，不支持 raw。'
        encoded = raw_json({'complete': True, 'metadata': result, 'mes_write_performed': False})
        if len(encoded) > 80000:
            raise ValueError('元数据超过输出上限；请查询具体数据集或工具。')
        return encoded
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return raw_json({'complete': False, 'error': str(exc), 'mes_write_performed': False})


@mcp.tool
async def execute_camstar_read_plan(plan: read_plan.ReadPlan) -> str:
    """一次执行受控只读JSON计划，零内部模型回合，复用现有工具。先get_camstar_read_metadata查看schema。
    version=1，steps为带id/op的DAG：dataset结构化选列/eq/in/is_null/gt/gte/lt/lte/分页；
    aggregate数据库侧受控GROUP BY与count/distinct_count/min/max/sum下推汇总（不受500行明细限制）；
    call调用审核只读工具，foreach最多20项；select投影、group本地精确汇总、join等值关联。
    引用格式{"$ref":"orders#/data","column":"MfgOrderId"}；foreach参数{"$item":"/ContainerId"}。
    output须为引用对象，如{"rows":{"$ref":"orders#/data"}}，不可写裸字符串。最多12步、4并发、500行、30工具调用、120秒。
    所有步骤结构先验证，动态引用参数在解析后再验证；上游失败跳过后续，上游不完整禁止汇总。
    500行限制针对结构化数据集和本地变换；原工具沿用原分页。不接受原始SQL/Python/URL/写入/预览。
    编排 get_spec/get_product/get_operation/get_mfgorder 必须显式指定 view=summary 或对应关联视图，不支持 raw。
    每步返回来源、完整性和耗时；生产结果不缓存、跨查询不保证事务快照。
    """
    try:
        return raw_json(await read_plan.run(plan))
    except Exception as exc:
        return raw_json({'complete': False, 'error': str(exc)[:2000], 'mes_write_performed': False,
                         'stage': 'plan_validation'})


@mcp.tool
async def run_camstar_read_template(
    template: Literal['order_dates', 'step_execution_history', 'active_order_progress', 'product_wip_progress'],
    parameters: OrderDatesParameters | StepExecutionHistoryParameters | ActiveOrderParameters | ProductWipParameters,
) -> str:
    """一次调用已验证的只读模板，不需要编写SQL或多轮探索。
    active_order_progress参数{"scope":"wip"}，查询当前活动工单的生产进度与容器分布，按实际在制容器关联工单，不依赖登记开工量。
    product_wip_progress参数{"product_name":"WM-900A"}，可选product_revision/include_closed/timezone/preview_limit，数据库侧聚合该产品在制或全部关联容器、冻结数及工单/工步分布。
    order_dates参数{"order_names":["MO-1","MO-2"],"timezone":"Asia/Shanghai"}，最多20工单，
    返回计划开工、MES生产开工/完成、全部当前关联容器数量、最早实际首箱开工（含关闭容器）。
    step_execution_history参数{"step_name":"010-CELL-INSP","view":"containers"}，可选workflow_name/txn_types/start_gmt/end_gmt/include_reversed/timezone/preview_limit，
    数据库侧精确统计该工步去重容器数、总执行次数、事务类型分布并返回预览行。
    复用同一只读执行器；无写入，无生产结果缓存。
    """
    try:
        from tools.read_templates import order_dates, product_wip_progress, step_execution_history
        if isinstance(parameters, BaseModel):
            parameters = parameters.model_dump(exclude_none=True)
        if template == 'active_order_progress':
            from tools.read_templates import active_order_progress
            return raw_json(await active_order_progress(parameters))
        if template == 'product_wip_progress':
            return raw_json(await product_wip_progress(parameters))
        if template == 'order_dates':
            return raw_json(await order_dates(parameters))
        if template == 'step_execution_history':
            return raw_json(await step_execution_history(parameters))
        raise ValueError('模板不存在。')
    except Exception as exc:
        return raw_json({'complete': False, 'error': str(exc)[:2000], 'mes_write_performed': False})
