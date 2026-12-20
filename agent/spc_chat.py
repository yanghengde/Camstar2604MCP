"""Direct chat rendering for explicit read-only SPC requests."""
import asyncio
import json
import re
import sqlite3
import uuid
from datetime import datetime

from core import chat_charts as charts
from tools import spc_discovery as discovery


def intent(messages):
    if not messages or messages[-1].get('role')!='user':return None
    text=str(messages[-1].get('content','')).strip().lower()
    if len(text)>110 or re.search('不要|无需|不用|不需要|别画|不画|不出图|不展示|禁止|删除|修改|登记|写入|配置|创建|更新|解释|为什么|怎么|如何|原生|放行|判定|测试一下',text):
        return None
    previous=next((str(m.get('content','')).lower() for m in reversed(messages[:-1]) if m.get('role')=='user'),'')
    direct=bool(re.search(r'spc|控制图|i[-_ ]?mr|xbar[-_ ]?r',text))
    if not direct and not re.search(r'spc|控制图|示例图|展示图',previous):return None
    if re.search('历史图|历史.*图表|历史.*spc.*图|之前.*(?:图|测试)|曾经.*图|保存.*图|本地.*图|图.*本地|找回.*图',text):
        return 'history'
    if re.fullmatch(r'(?:请|帮我|给我|直接|看看|来|看|展示|显示|画|一些|几张|一张|一下|个|的|生成|\s)*(?:spc\s*(?:控制)?图表?|控制图)[吧呗。！!？?\s]*',text):
        return 'demo'
    if re.search('示例|样例|模拟|演示|例图|直接展示图',text) and ('图' in text or 'spc' in text):
        return 'demo'
    if re.search('全局|所有.*参数|有哪些.*数据|查询.*数据源',text) and not re.search('画|绘|展示.*图|出图',text):
        return 'list'
    if re.search(r'从系统.*找|系统中.*找|自动.*找|找.*(?:数据|参数).*图|现场.*趋势|实测.*图|参数走势图|全局.*图',text):
        if not re.search(r'容器|工单|container|[a-z]+[-_][a-z0-9]|基线|控制限|判异',text):
            return 'trend'
    return None


def examples(text):
    text=text.lower()
    matches=[kind for kind,pattern in (
        ('i_mr',r'i[-_ ]?mr|单值'),('xbar_r',r'xbar[-_ ]?r|均值'),
        ('np',r'(?<![a-z])np(?![a-z])|不良品数'),('p',r'(?<![a-z])p(?![a-z])|不良品率'),
        ('u',r'(?<![a-z])u(?![a-z])|单位缺陷'),('c',r'(?<![a-z])c(?![a-z])|(?<!单位)缺陷数'))
        if re.search(pattern,text)]
    if matches:return matches
    if re.search('全部|所有|六|6',text):return ['i_mr','xbar_r','p','np','c','u']
    return ['i_mr'] if re.search('一张|一个|1张',text) else ['i_mr','xbar_r','p','u']


async def render(messages,username,session):
    mode=intent(messages)
    if not mode:return None
    text=messages[-1]['content']
    events,extra,lines=[],[],[]
    if not charts.ENABLE_CHAT_CHARTS and mode!='list':
        return [],[], '聊天图表功能已关闭，无法在本页展示。'
    async def add(tool,args,summary,payload=None):
        cid='call_'+uuid.uuid4().hex
        call=dict(id=cid,type='function',function=dict(name=tool,arguments=json.dumps(args,ensure_ascii=False)))
        extra.extend([dict(role='assistant',tool_calls=[call]),dict(role='tool',name=tool,tool_call_id=cid,
                      content=json.dumps(summary,ensure_ascii=False))])
        events.append(dict(type='step',func=tool,args=call['function']['arguments']))
        if payload:
            desc=await asyncio.to_thread(charts.STORE.save,username,session,cid,payload)
            events.append(dict(type='chart',chart=desc))
    try:
        if mode=='history':
            key=re.search(r'[「“"]([^」”"]{1,80})[」”"]|(?<![a-zA-Z])[a-zA-Z][a-zA-Z0-9_-]{1,79}',re.sub('spc',' ',text,flags=re.I))
            keyword=(key.group(1) or key.group(0)) if key else ''
            page=re.search(r'第\s*(\d{1,5})\s*页',text)
            offset=max(0,int(page.group(1))-1)*8 if page else 0
            keyword=keyword.upper().replace('-','_') if keyword.lower() in ('i-mr','xbar-r') else keyword
            records=await asyncio.to_thread(charts.STORE.recent_spc,username,keyword,9,offset)
            for created,payload in records[:8]:
                stamp=datetime.fromtimestamp(created).strftime('%Y-%m-%d %H:%M')
                copy=dict(payload,tool='replay_spc_chart',subtitle=f'历史快照 {stamp} · '+payload['subtitle'])
                await add('replay_spc_chart',dict(keyword=keyword,offset=offset),dict(title=payload['title'],created=stamp),copy)
            lines.append(f'已展示 {min(8,len(records))} 张历史快照，保留原数据和控制限，未重新查询 MES。' if records
                         else '当前用户在本页没有匹配的 SPC 图表快照。')
            if len(records)>8:lines.append(f'还有记录，可输入“SPC 历史图第 {offset//8+2} 页”。')
        elif mode=='demo':
            for kind in examples(text):
                raw=await discovery.generate_spc_example(kind)
                payload=charts.build('generate_spc_example',raw)
                if not payload:raise ValueError('示例结果未通过图表校验')
                await add('generate_spc_example',dict(chart_type=kind),dict(title=payload['title'],synthetic=True),payload)
            lines.append('以上为模拟数据，每图 20 组观测，按固定教学控制限计算。红点表示越限，不用于生产放行。')
        elif mode=='list':
            page=re.search(r'第\s*(\d{1,5})\s*页',text)
            offset=max(0,int(page.group(1))-1)*10 if page else 0
            data=json.loads(await discovery.list_spc_data_sources(offset=offset))
            await add('list_spc_data_sources',dict(offset=offset),data)
            if 'error' in data:lines.append('全局查询未完成，不能判断是否有数据。')
            else:
                lines.append(f"本页找到 {len(data['rows'])} 组 MES 数值采集候选序列。")
                for row in data['rows']:
                    lines.append(f"- {row['ContainerName']} · {row['DataName']} · {row['PointCount']} 点 · 最近 {row['LastGMT']} GMT")
                if data['has_more']:lines.append(f'还有记录，可输入“SPC 全局数据第 {offset//10+2} 页”。')
        else:
            raw=await discovery.find_spc_trend()
            result=json.loads(raw)
            payload=charts.build('find_spc_trend',raw)
            if payload:
                row=result['discovery']
                lines.append(f"已核验 {row['ContainerName']} 的 {row['DataName']}，按 GMT 顺序展示 {len(result['points'])} 个原始点。未计算控制限或判异。")
                await add('find_spc_trend',{},dict(source=row,points=result['points']),payload)
            else:
                await add('find_spc_trend',{},result)
                lines.append('未找到可核实的趋势窗口。'+str(result.get('error','请检查数据来源。')))
    except (ValueError,KeyError,TypeError,AttributeError,TimeoutError,OSError,sqlite3.Error):
        lines.append('部分查询或图表加载失败，无法据此判断数据为空。')
    return events,extra,'\n'.join(lines)
