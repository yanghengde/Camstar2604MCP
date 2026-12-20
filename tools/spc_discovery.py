"""Bounded SPC discovery and reproducible examples. No MES writes."""
import json
from typing import Literal

from tools import mcp, quality as q, quality_spc as spc, quality_spc_attributes as attr
from tools import quality_spc_history as history

FIELDS = ('m.ContainerId','c.ContainerName','d.DataName','d.DataPointId','d.DataCollectionDefId',
          'd.UOMId','d.DataType', *('m.'+k for k in history.PROCESS_IDS+history.OPTIONAL_PROCESS_IDS))
JOIN = history.HISTORY_JOIN+' JOIN Container c ON c.ContainerId=m.ContainerId'
WHERE = 'm.ReversalStatus=1 AND d.DataType IN (1,2,3,9) AND d.DataValue IS NOT NULL'


@mcp.tool
async def list_spc_data_sources(parameter_name:str='', container_name:str='', offset:int=0, limit:int=10)->str:
    """全局查询 MES 数值采集序列。可按参数名、容器名精确筛选，按同容器/参数/定义/单位/工艺分组。候选数量不等于可用点数，出图需核实完整窗口。"""
    try:
        q.paging(offset,limit)
        filters=WHERE
        for key,value in [('d.DataName',parameter_name),('c.ContainerName',container_name)]:
            if value:
                filters+=' AND '+key+'='+q.literal(q.text(value))
        fields=','.join(FIELDS)
        sql=(f'SELECT {fields},COUNT(*) AS PointCount,MIN(m.TxnDateGMT) AS FirstGMT,'
             f'MAX(m.TxnDateGMT) AS LastGMT{JOIN} WHERE {filters} GROUP BY {fields} '
             f'ORDER BY COUNT(*) DESC,MAX(m.TxnDateGMT) DESC,{fields} OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY')
        rows=await q.sql_rows(sql,limit+1)
        return q.encode(dict(rows=rows[:limit],has_more=len(rows)>limit,
                             next_offset=offset+limit if len(rows)>limit else None,offset=offset))
    except (ValueError,TypeError,KeyError,TimeoutError) as exc:
        return q.encode(dict(error=str(exc) or '全局查询超时',complete=False))


@mcp.tool
async def find_spc_trend(parameter_name:str='', container_name:str='', offset:int=0)->str:
    """从系统自动寻找可出图的实测参数。每页最多核实10组，每组最近100点，逐组验证原始GMT顺序和完整性。仅画趋势，不推断控制限。"""
    data=json.loads(await list_spc_data_sources(parameter_name,container_name,offset))
    if 'error' in data:return q.encode(data)
    skipped=[]
    for row in data['rows']:
        try:
            clauses=[WHERE]
            for field in FIELDS:
                value=row[field.split('.')[1]]
                clauses.append(field+'='+q.literal(str(value)) if value not in ('',None)
                               else f"NULLIF({field},'') IS NULL")
            ids=await q.sql_rows('SELECT TOP 100 d.DataPointHistoryDetailId'+JOIN+' WHERE '+
                ' AND '.join(clauses)+' ORDER BY m.TxnDateGMT DESC,d.DataPointHistoryDetailId DESC',100)
            keys=[r['DataPointHistoryDetailId'] for r in reversed(ids)]
            if not keys:raise ValueError('候选窗口已变化')
            trend=json.loads(await history.get_spc_parameter_trend(keys))
            if trend.get('complete') is not True:raise ValueError(trend.get('error') or '窗口未核实')
            trend.update(discovery=row,skipped=skipped,next_offset=data['next_offset'])
            return q.encode(trend)
        except (ValueError,TypeError,KeyError,TimeoutError) as exc:
            skipped.append(dict(container=row['ContainerName'],parameter=row['DataName'],reason=str(exc)[:220]))
    return q.encode(dict(error='本页候选未通过核验' if skipped else '本页无候选序列',
                         skipped=skipped,next_offset=data['next_offset'],complete=False))


@mcp.tool
async def generate_spc_example(chart_type:Literal['i_mr','xbar_r','p','np','c','u']='i_mr')->str:
    """直接生成一张可在聊天展示的 SPC 模拟示例图，支持 I-MR、Xbar-R、p、np、c、u。固定教学配置，本地计算，不调用 MES。"""
    context=dict(characteristic='模拟 · '+{'i_mr':'注胶量','xbar_r':'焊点拉力','p':'不良品率',
        'np':'不良品数','c':'缺陷数','u':'单位缺陷数'}[chart_type],
        unit={'i_mr':'g','xbar_r':'N'}.get(chart_type,'件'),process_scope='独立模拟工序',
        data_reference='demo-v1',order_reference='模拟观测序号')
    controls=dict(reference='模拟教学控制限',version='v1')
    points=[]
    for i,v in enumerate([0,1,-1,2,0,-2,1,0,2,1,-1,0,3,2,1,9,2,-1,0,1],1):
        item=dict(observation_id=f'D{i}',sequence=i)
        if chart_type in ('i_mr','xbar_r'):
            item['values']=[str(10+v/10)] if chart_type=='i_mr' else [str((500+2*v+x)/10) for x in (-8,-3,0,3,8)]
        else:
            n=200 if chart_type in ('c','np') else 200+50*(i%4)
            item.update(count=n//20+v*(2 if v==9 else 1),inspected_units=str(n))
        points.append(item)
    if chart_type in ('i_mr','xbar_r'):
        single=chart_type=='i_mr'
        controls.update(subgroup_size=1 if single else 5,center='10' if single else '50',
            sigma='0.2' if single else '0.4472135955',dispersion_center='0.226' if single else '2.326',
            dispersion_lcl='0',dispersion_ucl='0.738' if single else '4.918')
        result=spc.analyze(chart_type=chart_type,points=points,context=context,rules=['beyond_3sigma'],controls=controls)
    else:
        controls.update(rate='0.05',inspected_units='200' if chart_type in ('np','c') else None)
        result=attr.analyze(chart_type=chart_type,points=points,context=context,rule='beyond_3sigma',
            count_kind='nonconforming_units' if chart_type in ('p','np') else 'nonconformities',controls=controls)
    return q.encode(dict(result,synthetic=True))
