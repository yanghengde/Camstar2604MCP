"""Resource master data and native activation/setup/throughput/collection plans."""
import asyncio
import copy
import json
import re
import uuid
from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from tools import mcp
from tools import resource_execution as plans
from tools.boms import encode
from tools.bom_modeling import stable, scalar, lookup
from tools.collection_modeling import name, matches
from tools.process_context import ReadContext
from tools.modeling_details import raw_json, _has_next_link
from tools.production_reporting import query_rows, identifier, sql_boolean, sql_number
from core.http_client import request
from config import CAMSTAR_BASE_URL, CAMSTAR_SHOPFLOOR_BASE_URL

MASTER_FIELDS={'description':'Description','notes':'Notes','vendor_model':'VendorModel',
              'vendor_serial_number':'VendorSerialNumber','nickname':'NickName','fully_qualified_name':'FullyQualifiedName',
              'recipe_pattern':'RecipePattern','clearance_level':'ClearanceLevel',
              'factory_level':'FactoryLevel','factory_level_index':'FactoryLevelIndex'}
MASTER_REFS={'factory':('Factories','Factory'),'parent_resource':('Resources','ParentResource'),
             'resource_type':('ResourceTypes','ResourceType'),
             'resource_family':('ResourceFamilies','ResourceFamily'),'maintenance_class':('MaintenanceClasses','MaintenanceClass'),
             'status_model':('ResourceStatusModels','ResourceStatusModel'),'vendor':('Vendors','Vendor')}
MASTER_LENGTHS={'Description':255,'Notes':2000,'VendorModel':30,'VendorSerialNumber':30,'NickName':100,
                'FullyQualifiedName':500,'RecipePattern':1000}
MASTER_SCHEMA={'type':'object','additionalProperties':False,'properties':{
    **{k:{'anyOf':[{'type':'string','maxLength':MASTER_LENGTHS[v]},{'type':'null'}]} for k,v in MASTER_FIELDS.items() if k not in ('clearance_level','factory_level','factory_level_index')},
    **{k:{'anyOf':[{'type':'string'},{'type':'null'}]} for k in MASTER_REFS},
    'clearance_level':{'type':'integer','enum':[1,2]},
    'factory_level':{'anyOf':[{'type':'integer','enum':[1,2,3]},{'type':'null'}]},
    'factory_level_index':{'anyOf':[{'type':'integer'},{'type':'null'}]}}}


def text(value, label, limit=2000):
    if not isinstance(value,str) or len(value.encode('utf-16-le'))//2>limit or '\x00' in value: raise ValueError(label+'文本无效/过长（上限'+str(limit)+'）。')
    return value


def ref_id(value):
    return identifier((value or {}).get('InstanceId') or (value or {}).get('InstanceID'))


async def read_resource(resource_name, instance_id=None):
    ref={'Name':name(resource_name)} if resource_name else {}
    if instance_id: ref['InstanceID']=identifier(instance_id)
    return await ReadContext(2).resolve('Resources',ref,revisioned=False)


async def operational(resource):
    rid=identifier(resource['InstanceID'])
    rows=await query_rows('SELECT r.ResourceId,r.ResourceName,r.ChangeCount AS ResourceChangeCount,r.IsFrozen,'
        'r.ParentResourceId,r.FactoryLevel,r.MaintenanceClassId,r.ResourceStatusModelId,r.ProductionStatusId,'
        'p.ChangeCount AS StatusChangeCount,p.Availability,p.StatusId,p.ReasonId,p.ResourceState,p.SetupId,'
        'p.ProductId,p.Run,p.TotalThruputQty,p.TotalThruputQty2,p.UOMId,p.UOM2Id,p.LastThruputDateGMT,'
        'p.ActiveMfgOrderId,p.MfgOrderId,p.LastRevTxnId,'
        '(SELECT COUNT(*) FROM ResourceDef ch WHERE ch.ParentResourceId=r.ResourceId) AS ChildCount '
        'FROM ResourceDef r LEFT JOIN ProductionStatus p ON r.ProductionStatusId=p.ProductionStatusId '
        f"WHERE r.ResourceId='{rid}'")
    if len(rows)!=1 or rows[0].get('ResourceId')!=rid or rows[0].get('ResourceName')!=resource['Name']:
        raise ValueError('设备持久身份未唯一核实。')
    return rows[0]


async def maintenance_rows(rid, req_id=None):
    rid=identifier(rid)
    rows=await query_rows('SELECT TOP 201 a.AssignedMaintReqId,a.ParentId,a.MaintenanceReqId,a.ActivationDateGMT,'
        'a.ChangeHistoryId,s.MaintenanceStatusId,s.ResourceId,s.StatusId,s.LastRevTxnId '
        'FROM AssignedMaintReq a LEFT JOIN MaintenanceStatus s ON s.AssignedMaintReqId=a.AssignedMaintReqId '
        f"WHERE a.ParentId='{rid}'"+(f" AND a.MaintenanceReqId='{identifier(req_id)}'" if req_id else '')+' ORDER BY a.AssignedMaintReqId')
    if len(rows)>200: raise ValueError('维护要求超过读取上限。')
    return rows


def runtime_allowed(resource, state):
    if resource.get('IsFrozen') is not False or resource.get('InstanceLocked') is True or sql_boolean(state.get('IsFrozen'),'设备冻结'):
        raise ValueError('设备已冻结/锁定或冻结状态未知。')
    if sql_number(state.get('ChildCount'),'子设备数',integer=True):
        raise ValueError('本入口仅支持独立资源或末级设备；含子设备的层级节点级联影响须另行配置和验收。')
    if state.get('ParentResourceId'):
        level = state.get('FactoryLevel') if state.get('FactoryLevel') not in (None, '') else resource.get('FactoryLevel')
        if str(level) != '3':
            raise ValueError('本入口仅支持独立资源或工厂层级树末级设备(FactoryLevel=3)；非末级层级节点须另行配置和验收。')
    identifier(state.get('ProductionStatusId'))


async def resolve_ref(entity, value, dependencies, revision=''):
    ref={'Name':name(value)}
    if revision: ref['Revision']=name(revision)
    obj=await ReadContext(2).resolve(entity,ref,revisioned=bool(revision))
    if revision and obj.get('Status')!=1: raise ValueError(entity+'引用须为Active。')
    dependencies.append({'entity':entity,'id':obj['InstanceID'],'configuration':stable(obj)})
    result={'name':obj['Name'],'instanceId':identifier(obj['InstanceID'])}
    if revision: result.update(revision=obj['Revision'],useROR=False)
    return result,obj


async def native_preview(service, body, collection_kind=None):
    fields='Resource,Comments'
    params={'execute':'false'}
    if service=='ResourceActivation':
        fields='MaintenanceReq,Comments'; params['$expand']='ServiceDetails'
    elif service in ('ResourceSetup','ResourceSetupTransition'):
        fields+=',Availability,ResourceStatusCode,ResourceStatusReason,Setup,Product,Run,ResourceState'
    elif service=='ResourceThruput': fields+=',Qty,Qty2,UOM,UOM2,Product,Setup,Run'
    elif service=='CollectResourceData':
        fields+=',DataCollectionDef,ParametricDataDefType'
        params['$expand']=('ParametricData($expand=shopfloor.DPCollection/DPCollectionGroups($expand=ServiceDetails($expand=Samples)))'
                           if collection_kind=='point' else 'ParametricData($expand=shopfloor.DataPointSummary/DataPointDetails)')
    params['$select']=fields
    raw=await request('POST','/api/'+service,body=body,params=params,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,response_formatter=raw_json)
    response=json.loads(raw); data=response.get('data',response)
    if response.get('error') or data.get('error') or data.get('ErrorCode') or _has_next_link(response): raise ValueError('原生非执行预览失败/不完整。')
    if service=='ResourceActivation':
        if ref_id(data.get('MaintenanceReq'))!=body['maintenanceReq']['instanceId']: raise ValueError('维护要求预览身份不符。')
        rows=data.get('ServiceDetails')
        if not isinstance(rows,list) or len(rows)!=1 or ref_id(rows[0].get('Resource'))!=body['serviceDetails'][0]['resource']['instanceId']:
            raise ValueError('激活预览未完整回显唯一目标设备。')
        if sql_boolean(rows[0].get('ClassActivated'),'维护类激活回显'): raise ValueError('该维护要求已由维护类激活，不能覆盖其激活关系。')
        if sql_boolean(rows[0].get('Activated'),'激活回显') is not body['serviceDetails'][0]['activated']: raise ValueError('激活意图回显不符。')
    else:
        if ref_id(data.get('Resource'))!=body['resource']['instanceId']: raise ValueError('原生预览设备身份不符。')
        for key in ('availability','qty','qty2','run'):
            if key not in body: continue
            actual=data.get(key[0].upper()+key[1:])
            if key in ('availability','qty','qty2'): actual=sql_number(actual,key,integer=key=='availability')
            if actual!=body[key]: raise ValueError('原生预览字段不符：'+key)
        for key,field in [('setup','Setup'),('product','Product'),('uom','UOM'),('uoM2','UOM2'),('resourceStatusCode','ResourceStatusCode'),('resourceStatusReason','ResourceStatusReason')]:
            if key in body and body[key] and ref_id(data.get(field))!=body[key]['instanceId']: raise ValueError('原生预览引用不符：'+field)
    if service=='CollectResourceData': verify_collection_echo(body,data,{'collection_kind':collection_kind})
    # Store only stable intent, not transient service CDOS / timestamps.
    return stable(data)


async def guarded_preview(service, body, fields, expand=None):
    selected = (*fields, 'ProcessESignatures', 'ESigRequirement', 'AdditionalESigReqs', 'Comments')
    params = {'execute': 'false', '$select': ','.join(selected)}
    if expand:
        params['$expand'] = expand
    raw = await request('POST', '/api/' + service, body=body, params=params,
                        base_url=CAMSTAR_SHOPFLOOR_BASE_URL, response_formatter=raw_json)
    try:
        response = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError(service + ' 非执行预检失败，MES 未返回可核实的回显。') from None
    if not isinstance(response, dict):
        raise ValueError(service + ' 预检响应形状无效。')
    data = response.get('data', response)
    if (not isinstance(data, dict) or response.get('error') or response.get('ErrorCode')
            or data.get('error') or data.get('ErrorCode') or _has_next_link(response)
            or data.get('Comments') != body['comments']
            or not sql_boolean(data.get('ProcessESignatures'), '原生签名校验')
            or data.get('ESigRequirement') is not None or data.get('AdditionalESigReqs') not in (None, [])):
        raise ValueError(service + ' 预检未确认事务标记或原生签名校验，或返回了签名要求。')
    return data


async def master(args):
    action=args['action']; n=name(args['resource_name']); text(n,'设备名称',100); changes=args['changes']
    if action not in ('create','update') or not isinstance(changes,dict) or set(changes)-(set(MASTER_FIELDS)|set(MASTER_REFS)):
        raise ValueError('主数据操作/字段无效；运行状态、设置及计数须使用原生事务。')
    before=None; state=None; deps=[]
    if action=='create':
        if await lookup('Resources',n): raise ValueError('设备名称已存在。')
    else:
        before=await read_resource(n,args.get('resource_instance_id')); state=await operational(before)
        if before.get('IsFrozen') is not False or before.get('InstanceLocked') is True: raise ValueError('设备冻结/锁定状态不允许维护。')
        if not changes: raise ValueError('修改内容为空。')
    body={'name':n} if action=='create' else {}
    expected=stable(before) if before else {'Name':n}
    for key,field in MASTER_FIELDS.items():
        if key not in changes: continue
        value=changes[key]
        if key=='clearance_level':
            if type(value) is not int or value not in (1,2): raise ValueError('clearance_level须为1/2。')
        elif key=='factory_level':
            if value is not None and (type(value) is not int or value not in (1,2,3)): raise ValueError('factory_level须为1(Area)/2(Cell)/3(Equipment)或null。')
        elif key=='factory_level_index':
            if value is not None and type(value) is not int: raise ValueError('factory_level_index须为整数或null。')
        elif value is not None: text(value,key,MASTER_LENGTHS[field])
        body[field[0].lower()+field[1:]]=value; expected[field]=value
    for key,(entity,field) in MASTER_REFS.items():
        if key not in changes: continue
        value=changes[key]
        if key=='status_model' and action!='create': raise ValueError('已有资源的状态模型迁移须单独核实，不在普通字段更新中替换。')
        if value is None: payload=None; expected[field]=None
        else:
            payload,obj=await resolve_ref(entity,value,deps); expected[field]={'Name':obj['Name']}
        body[field[0].lower()+field[1:]]=payload
    rid=before['InstanceID'] if before else None
    return {'kind':'master','action':action,'name':n,'resource_id':rid,'resources':['resource-name:'+n.casefold()]+(['resource:'+rid] if rid else []),
        'before':stable(before),'state_before':state,'expected':expected,'dependencies':deps,'method':'POST' if action=='create' else 'PUT',
        'path':'/api/Resources'+('/'+rid if rid else ''),'body':body}


async def transaction(args):
    kind=args['kind']; resource=await read_resource(args['resource_name'],args.get('resource_instance_id')); state=await operational(resource)
    runtime_allowed(resource,state); rid=resource['InstanceID']; deps=[]
    for key in ('setup','product'):
        if bool(args.get(key+'_name')) != bool(args.get(key+'_revision')): raise ValueError(key+'名称与版本须一起明确提供。')
    marker=args['_marker']
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}',marker): raise ValueError('事务标记无效。')
    comments=marker+(' '+text(args.get('comments',''),'comments',180) if args.get('comments') else '')
    body={'resource':{'name':resource['Name'],'instanceId':rid},'comments':comments}; expected={}; extra={}
    if kind=='activation':
        if type(args['activated']) is not bool: raise ValueError('activated须为布尔值。')
        entity={'date':'DateReqs','recurring_date':'RecurringDateReqs','throughput':'ThruputReqs'}.get(args['maintenance_req_kind'])
        if not entity: raise ValueError('须明确日期/周期日期/吞吐维护要求类型。')
        req,obj=await resolve_ref(entity,args['maintenance_req_name'],deps,name(args['maintenance_req_revision']))
        rows=await maintenance_rows(rid,obj['InstanceID'])
        if len(rows)>1: raise ValueError('设备维护激活关系不唯一。')
        active=bool(rows)
        if active==args['activated']: raise ValueError('维护要求已经处于目标激活状态，无需重复提交。')
        body={'maintenanceReq':req,'comments':comments,'serviceDetails':[{'resource':body['resource'],'activated':args['activated'],'originalActivated':active}]}
        service='ResourceActivation'; extra.update(maintenance_before=rows,maintenance_req_id=obj['InstanceID']); expected={'activated':args['activated']}
    elif kind=='setup':
        availability=args['availability']
        if type(availability) is not int or availability not in (1,2): raise ValueError('availability须为1=可用/2=不可用。')
        body['availability']=availability; expected['Availability']=availability
        service='ResourceSetupTransition' if args['transition'] else 'ResourceSetup'
        if args['transition'] and not args.get('status_code'): raise ValueError('设置转换须明确目标状态码。')
        for key,entity,field,idfield in [('setup','Setups','SetupId','SetupId'),('product','Products','ProductId','ProductId')]:
            supplied=args.get(key+'_name')
            if supplied:
                payload,obj=await resolve_ref(entity,supplied,deps,name(args.get(key+'_revision')))
            elif state.get(idfield):
                obj=await ReadContext(1).resolve(entity,{'InstanceID':identifier(state[idfield])})
                payload={'name':obj['Name'],'revision':obj['Revision'],'instanceId':obj['InstanceID'],'useROR':False}
                deps.append({'entity':entity,'id':obj['InstanceID'],'configuration':stable(obj)})
            else: payload=None
            if payload: body[key]=payload; expected[field]=payload['instanceId']
        if type(args['transition']) is not bool: raise ValueError('transition须为布尔值。')
        if args.get('run') is not None: body['run']=text(args['run'],'run',30); expected['Run']=body['run']
        elif state.get('Run'): body['run']=state['Run']; expected['Run']=state['Run']
        for key,entity,field in [('status_code','ResourceStatusCodes','StatusId'),('status_reason','ResourceStatusReasons','ReasonId')]:
            if args.get(key):
                payload,obj=await resolve_ref(entity,args[key],deps)
                body['resourceStatusCode' if key=='status_code' else 'resourceStatusReason']=payload; expected[field]=obj['InstanceID']
                if key=='status_code':
                    if obj.get('Availability')!=availability: raise ValueError('目标状态码与明确可用性冲突。')
                    if obj.get('ResourceState') is not None: expected['ResourceState']=obj['ResourceState']
        if state.get('ResourceStatusModelId'):
            model=await ReadContext(1).get('ResourceStatusModels',identifier(state['ResourceStatusModelId']),{'$expand':'Details'})
            if _has_next_link(model) or not isinstance(model.get('Details'),list) or len(model['Details'])>200: raise ValueError('状态模型转换规则不完整。')
            deps.append({'entity':'ResourceStatusModels','id':state['ResourceStatusModelId'],'configuration':stable(model)})
            if args['transition'] and state.get('StatusId'):
                old=await ReadContext(1).get('ResourceStatusCodes',identifier(state['StatusId']))
                if not any((r.get('Status') or {}).get('Name')==old['Name'] and (r.get('ToStatus') or {}).get('Name')==args['status_code'] for r in model['Details']):
                    raise ValueError('模型中不存在明确的当前状态到目标状态转换。')
        elif args['transition']: raise ValueError('设备未配置状态模型，不能以转换入口绕过配置。')
    elif kind=='throughput':
        if sql_number(state.get('Availability'),'设备可用性',integer=True)!=1: raise ValueError('吞吐仅支持明确Up的设备。')
        body['qty']=scalar('QtyRequired',args['quantity']); expected['Qty']=body['qty']
        unit,_=await resolve_ref('UOMs',args['unit_name'],deps); body['uom']=unit; expected['UOMId']=unit['instanceId']
        if args.get('quantity2') is not None:
            body['qty2']=scalar('QtyRequired',args['quantity2']); unit2,_=await resolve_ref('UOMs',name(args.get('unit2_name')),deps)
            body['uoM2']=unit2; expected.update(Qty2=body['qty2'],UOM2Id=unit2['instanceId'])
        elif args.get('unit2_name'): raise ValueError('第二单位须与明确第二数量一起提供。')
        if args.get('product_name'):
            product,_=await resolve_ref('Products',args['product_name'],deps,name(args.get('product_revision'))); body['product']=product
        elif state.get('ProductId'):
            obj=await ReadContext(1).resolve('Products',{'InstanceID':identifier(state['ProductId'])})
            body['product']={'name':obj['Name'],'revision':obj['Revision'],'instanceId':obj['InstanceID'],'useROR':False}
            deps.append({'entity':'Products','id':obj['InstanceID'],'configuration':stable(obj)})
        else: raise ValueError('须明确产品版本，或设备已有可核实当前产品。')
        expected['ProductId']=body['product']['instanceId']
        if state.get('SetupId'):
            obj=await ReadContext(1).resolve('Setups',{'InstanceID':identifier(state['SetupId'])})
            body['setup']={'name':obj['Name'],'revision':obj['Revision'],'instanceId':obj['InstanceID'],'useROR':False}; expected['SetupId']=obj['InstanceID']
        if state.get('Run'): body['run']=state['Run']; expected['Run']=state['Run']
        service='ResourceThruput'
    elif kind=='collection':
        from tools.collection_validation import validate_collection_values
        from tools.collection_submission import serialize
        from tools.collection_groups import validate_groups
        from tools.collection_modeling import read_definition, PLAN_DB as config_db, db_connect as config_connect
        ck=args['collection_kind']
        if ck=='point': raise ValueError('本环境CollectResourceData分组预览成功但提交未保存样本历史；分组资源采集执行已关闭。请使用已验收的user定义，不自动转换或重发原分组请求。')
        if ck=='user':
            validation=json.loads(await validate_collection_values(args['values'],args['definition_name'],args['definition_revision']))
            if validation.get('static_valid') is not True or validation.get('errors'): raise ValueError('设备采集静态校验未通过：'+json.dumps(validation.get('errors')))
            rows=[{'dataPoint':{'name':c['point'],'instanceId':identifier(c['point_instance_id'])},'dataValue':serialize(c)} for c in validation['checks']]
            if len(rows)!=len(args['values']): raise ValueError('采集值包含空值/无法序列化点。')
            parametric={'@odata.type':'#shopfloor.DataPointSummary','dataPointDetails':rows}
        elif ck=='point':
            validation,groups=await validate_groups(args['values'],args['definition_name'],args['definition_revision'])
            parametric={'@odata.type':'#shopfloor.DPCollection','dpCollectionGroups':groups}
        else: raise ValueError('collection_kind须为user/point。')
        definition=await read_definition(ck,name(args['definition_name']),name(args['definition_revision'])); did=identifier(definition['InstanceID'])
        if definition.get('Status')!=1: raise ValueError('采集定义须为Active。')
        if config_db.exists():
            with config_connect() as db:
                for raw, in db.execute("SELECT payload FROM plans WHERE state IN ('in_flight','unknown')"):
                    snap=json.loads(raw)['snapshot']
                    if snap.get('environment')==CAMSTAR_BASE_URL.rstrip('/') and snap['entity'] in ('UserDataCollectionDefs','DataPointCollectionDefs') and snap['name']==definition['Name']:
                        raise ValueError('采集定义存在未核实配置维护。')
        deps.append({'entity':'UserDataCollectionDefs' if ck=='user' else 'DataPointCollectionDefs','id':did,'configuration':stable(definition)})
        body.update(dataCollectionDef={'name':definition['Name'],'revision':definition['Revision'],'instanceId':did,'useROR':False},parametricData=parametric)
        extra.update(validation=validation,collection_kind=ck,definition_id=did); service='CollectResourceData'
    else: raise ValueError('资源事务类型无效。')
    if args.get('mfgorder_name'):
        order,obj=await resolve_ref('MfgOrders',args['mfgorder_name'],deps); body['mfgOrder']=order
        if body.get('product'):
            product=await ReadContext(2).resolve('Products',obj.get('Product'))
            if product['InstanceID']!=body['product']['instanceId']: raise ValueError('工单产品版本与明确产品不一致。')
            deps.append({'entity':'Products','id':product['InstanceID'],'configuration':stable(product)})
        expected['MfgOrderId']=obj['InstanceID']
    preview=await native_preview(service,body,extra.get('collection_kind'))
    return {'kind':kind,'service':service,'name':resource['Name'],'resource_id':rid,'resources':['resource:'+rid,'resource-name:'+resource['Name'].casefold()]+(['definition:'+extra['definition_id']] if kind=='collection' else []),
        'before':stable(resource),'state_before':state,'dependencies':deps,'expected':expected,'method':'POST','path':'/api/'+service,
        'body':body,'native_preview':preview,**extra}


def verify_collection_echo(body, data, extra):
    if ref_id(data.get('DataCollectionDef'))!=body['dataCollectionDef']['instanceId']: raise ValueError('采集预览定义身份不符。')
    summary=data.get('ParametricData') or {}; ck=extra['collection_kind']
    expected_type=7273 if ck=='user' else 8373
    if int(data.get('ParametricDataDefType',0))!=expected_type: raise ValueError('采集预览派生类型不符。')
    if ck=='user':
        rows=summary.get('DataPointDetails')
        want={r['dataPoint']['instanceId']:r['dataValue'] for r in body['parametricData']['dataPointDetails']}
        if not isinstance(rows,list) or len(rows)!=len(want): raise ValueError('设备采集点回显不完整。')
        got={ref_id(r.get('DataPoint')):r.get('DataValue') for r in rows}
    else:
        rows=summary.get('DPCollectionGroups')
        if not isinstance(rows,list): raise ValueError('设备分组采集未展开。')
        want={(g['group']['instanceId'],p['point']['instanceId'],s['cellName']):s['dataValue'] for g in body['parametricData']['dpCollectionGroups'] for p in g['serviceDetails'] for s in p['samples']}
        got={}
        for g in rows:
            for p in g.get('ServiceDetails',[]):
                for s in p.get('Samples',[]):
                    key=(ref_id(g.get('Group')),ref_id(p.get('Point')),s.get('CellName'))
                    if key in got: raise ValueError('设备采集回显样本重复。')
                    got[key]=s.get('DataValue')
    if got!=want: raise ValueError('设备采集回显点/组/样本/值不符。')


async def build(args,*,binding=None):
    if args['kind']=='mfg_operation':
        from tools.mfg_operation import snapshot
        return await snapshot(args,binding)
    if args['kind'] in ('model_transfer','broadcast'):
        from tools.shopfloor_exchange import snapshot
        return await snapshot(args,binding)
    if args['kind']=='export_control':
        from tools.export_import_control import snapshot
        return await snapshot(args,binding)
    if args['kind']=='rpt_update':
        from tools.rpt_limits import snapshot
        return await snapshot(args,binding)
    if args['kind']=='package_deployment':
        from tools.package_deployment import snapshot
        return await snapshot(args,binding)
    if args['kind']=='package_approval':
        from tools.package_approval import snapshot
        return await snapshot(args,binding)
    if args['kind']=='package_maintenance':
        from tools.package_maintenance import snapshot
        return await snapshot(args)
    if args['kind']=='package_status_batch':
        from tools.package_status_batch import snapshot
        return await snapshot(args)
    if args['kind']=='package_status':
        from tools.package_status import snapshot
        return await snapshot(args)
    if args['kind'] in ('activity_checklist','business_move'):
        from tools.business_execution import snapshot
        return await snapshot(args)
    if args['kind'] in ('hv_setup','class_activation'):
        from tools.resource_extensions import snapshot
        return await snapshot(args)
    if args['kind'] in ('part_lifecycle','part_fulfilment'):
        from tools.part_lifecycle import snapshot
        return await snapshot(args)
    if args['kind']=='operator_entry':
        from tools.operator_log_entries import snapshot
        return await snapshot(args)
    if args['kind'] == 'part_request':
        from tools.part_requests import snapshot
        return await snapshot(args)
    if args['kind'] == 'repair_job':
        from tools.repair_jobs import snapshot
        return await snapshot(args)
    if args['kind'] == 'maintenance_completion':
        return await maintenance_completion_snapshot(args)
    return await (master(args) if args['kind']=='master' else transaction(args))


async def assigned_completion(rid, req_id, *, include_job=False):
    job_column = ',s.JobId ' if include_job else ' '
    rows = await query_rows(
        'SELECT TOP 2 a.MaintenanceReqId,a.ActivationDateGMT,s.ResourceId,s.MaintenanceStatusId,s.ChangeCount,'
        's.MaintCompletionDateGMT,s.NextDateDueGMT,s.LastRevTxnId' + job_column +
        'FROM AssignedMaintReq a JOIN MaintenanceStatus s ON s.AssignedMaintReqId=a.AssignedMaintReqId '
        f"WHERE a.ParentId='{identifier(rid)}' AND s.ResourceId='{rid}' AND a.MaintenanceReqId='{identifier(req_id)}'"
    )
    if (len(rows) != 1 or rows[0].get('MaintenanceReqId') != req_id or rows[0].get('ResourceId') != rid
            or not rows[0].get('ActivationDateGMT')):
        raise ValueError('设备维护要求及当前状态未唯一核实。')
    identifier(rows[0].get('MaintenanceStatusId'))
    return rows[0]


async def maintenance_completion_snapshot(args):
    from core.modeling_payload import normalize_modeling_payload
    from tools.component_corrections import native_contract

    resource = await read_resource(args['resource_name'], args.get('resource_instance_id'))
    state = await operational(resource)
    runtime_allowed(resource, state)
    rid = identifier(resource['InstanceID'])
    entity = {'date': 'DateReqs', 'recurring_date': 'RecurringDateReqs',
              'throughput': 'ThruputReqs'}[args['maintenance_req_kind']]
    dependencies = []
    req, definition = await resolve_ref(entity, args['maintenance_req_name'], dependencies,
                                        name(args['maintenance_req_revision']))
    detail = await ReadContext(1).get(entity, req['instanceId'], {'$expand': 'Checklist'})
    if (detail.get('Name') != definition['Name'] or detail.get('Revision') != definition['Revision']
            or _has_next_link(detail) or detail.get('Checklist') != []):
        raise ValueError('检查表未完整核实为空，此入口只处理无检查项的维护完成。')
    if any(field not in definition or definition[field] for field in ('DataCollectionDef', 'ESigRequirement', 'DocumentSet')):
        raise ValueError('维护要求含采集、签名、文档或相关配置未核实。')
    current = await assigned_completion(rid, req['instanceId'],
                                        **({'include_job': True} if args.get('_native_preflight') else {}))
    marker = args['_marker']
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}', marker):
        raise ValueError('事务标记无效。')
    comments = marker + (' ' + text(args['comments'], 'comments', 180) if args['comments'] else '')
    schema, schemas = await native_contract('CompleteMaintenance')
    options = {'resetAll': False} if args.get('_native_preflight') else {}
    body = normalize_modeling_payload('CompleteMaintenance', {
        'resource': {'name': resource['Name'], 'instanceId': rid},
        'maintenanceReq': req, 'forceMaintenance': False, 'comments': comments, **options,
    }, schema, schemas, strict=True)
    if set(schema.get('required', ())) - body.keys():
        raise ValueError('现场维护完成契约包含额外必填字段。')
    snap = {'kind': args['kind'], 'name': resource['Name'], 'resource_id': rid,
            'resources': ['resource:' + rid], 'service': 'CompleteMaintenance',
            'method': 'POST', 'path': '/api/CompleteMaintenance', 'body': body,
            'before': current, 'expected': {'maintenance_status_id': current['MaintenanceStatusId']},
            'dependencies': dependencies, 'state_before': state}
    if args.get('_native_preflight'):
        if 'JobId' not in current or current['JobId']:
            raise ValueError('保养状态关联维修任务或关联未确认，须使用对应任务流程。')
        echo = await guarded_preview('CompleteMaintenance', body, ('Resource', 'MaintenanceReq', 'ForceMaintenance', 'ResetAll'))
        if (ref_id(echo.get('Resource')) != rid or ref_id(echo.get('MaintenanceReq')) != req['instanceId']
                or sql_boolean(echo.get('ForceMaintenance'), '强制保养标志')
                or sql_boolean(echo.get('ResetAll'), '完成全部保养标志')):
            raise ValueError('保养完成预检的设备、要求版本或强制选项不符。')
        snap.update(before=current, execute_params={'execute': 'true'},
                    native_preview={'resource_id': rid, 'maintenance_req_id': req['instanceId'],
                                    'force_maintenance': False, 'native_signature_checks_enabled': True})
    return snap


@mcp.tool
async def prepare_resource_maintenance_completion(
    resource_name: str, maintenance_req_name: str, maintenance_req_revision: str,
    maintenance_req_kind: Literal['date', 'recurring_date', 'throughput'] = 'date',
    resource_instance_id: str | None = None, comments: str = '',
) -> str:
    """为已经实际完成的简单保养准备 CompleteMaintenance 计划。核对设备、激活的明确版本及空检查表。共用 execute_resource_change。"""
    return await prepare(dict(kind='maintenance_completion', _native_preflight=True, **locals()))


@mcp.tool
async def prepare_activity_checklist(activity_name:str,activity_id:str,parent_id:str,template_name:str,
        template_revision:str,template_id:str,comments:str='')->str:
    """为已路由给当前员工的流程 Activity 首次分配固定版本检查表，最多20条。不填答、不覆盖，不用于容器活动或 Event。
    确认后 execute_resource_change，随后 reconcile_resource_change。"""
    return await prepare(dict(kind='activity_checklist',action='assign',**locals()))


@mcp.tool
async def get_change_package_context(package_name:str,package_id:str|None=None,include_approval:bool=False,
        decision_source:Literal['signature','plm']|None=None,approval_entry_id:str|None=None)->str:
    """按唯一包名只读核对变更包身份、责任人、流程版本、步骤、ECO/ECN 和最多 20 个受支持直接成员。
    decision_source 与 approval_entry_id 同传可查原生决策候选，不签批。
    include_approval=true 另查唯一审批表、目标系统和默认路径。可绑定原 ID。返回 identity 用于维护计划，当前状态不能单独证明曾经提交成功。"""
    from tools.package_maintenance import context
    try:
        result = await context(package_name,package_id)
        if decision_source is not None or approval_entry_id is not None:
            from tools.shopfloor_review import decisions
            from core.signature_channel import verified_channel
            with verified_channel():
                result['decision_context']=await decisions(result['package'],decision_source,approval_entry_id)
        if include_approval:
            from tools import package_approval as approval
            row = result['package']
            key = identifier(row['ChangePackageId'])
            sid = identifier(row['WorkflowStepId'])
            result['approval'] = dict(sheet=await approval.sheet_for(key),target=await approval.target_for(key),
                path=await approval.bp.one("SELECT TOP 2 PathId,FromStepId,ToStepId FROM Path "
                                           f"WHERE FromStepId='{sid}'"))
        return encode(result)
    except (ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError) as exc:
        return encode(dict(complete=False,error=str(exc) or '读取变更包失败。'))


class PackageObject(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    object_type: Literal['Operation','WorkCenter','Factory','UOM']
    object_name: str
    object_id: str


@mcp.tool
async def prepare_change_package(action:Literal['create','update','add','add_batch','detach'],
        package_name:str,owner_id:str,workflow_id:str,workflow_revision:str,step_id:str,comments:str,
        package_id:str|None=None,ecoecn:str|None=None,
        items:Annotated[list[PackageObject],Field(min_length=1,max_length=10)]|None=None)->str:
    """创建变更包、更新空包 ECO/ECN 或维护直接成员。create 不传 package_id，指定首步骤，其他动作须传原包 ID。
    create、update 只传 ecoecn 作为业务资料。add、detach 指定一个建模对象，add_batch 限空包 2 至 10 项。
    detach 只解除成员关系。核对预览后 execute_resource_change 单次提交，未知先 reconcile_resource_change。"""
    args = dict(kind='package_maintenance',**locals())
    try:
        if items is not None:
            args['items'] = [PackageObject.model_validate(item).model_dump() for item in items]
    except (TypeError,ValueError):
        return encode(dict(submitted=False,error='请明确建模对象的受支持类型、原名和 ID。'))
    return await prepare(args)


class ChangePackageMember(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    package_name: str
    package_id: str


@mcp.tool
async def prepare_change_package_status_batch(action:Literal['reopen','close','void'],
        packages:Annotated[list[ChangePackageMember],Field(min_length=2,max_length=10)],
        workflow_id:str,workflow_revision:str,step_id:str,comments:str)->str:
    """批量重开、关闭或作废 2 至 10 个同责任人、同流程版本和步骤的空变更包。每项须有原包名和 ID。
    核对原因和全体成员后 execute_resource_change 原生整批提交一次，reconcile_resource_change 逐包核实。
    作废后不可通过本入口重开。部分未知时禁止重发、拆分或补交。"""
    args = dict(kind='package_status_batch',**locals())
    try:
        args['packages'] = [ChangePackageMember.model_validate(item).model_dump() for item in packages]
    except (TypeError,ValueError):
        return encode(dict(submitted=False,error='请仅提供成员原始包名和 ID。'))
    return await prepare(args)


@mcp.tool
async def get_rpt_control_limits(factory_name:str,factory_id:str,product_id:str|None=None,
        workflow_id:str|None=None,step_id:str|None=None)->str:
    """查询工厂剩余加工时间 RPT 控制限及全厂周、月、季待处理队列。可同时指定产品、流程和步骤 ID 筛选控制限。"""
    from tools.rpt_limits import context
    try:
        return encode(await context(factory_name,factory_id,product_id,workflow_id,step_id))
    except (ValueError,TypeError,KeyError) as exc:
        return encode(dict(error=str(exc),submitted=False))


@mcp.tool
async def prepare_rpt_control_limits_update(factory_name:str,factory_id:str,product_id:str,workflow_id:str,
        step_id:str,queue_id:str,limit_id:str,month:str,comments:str,allow_queue_consumption:StrictBool=False, engine:Literal['standard','hpe_exclusive']='standard')->str:
    """先 get_rpt_control_limits。 hpe_exclusive 仅限已取得 MES 独占窗口，禁止并发及自动重试。仅月度 YYYYMM 已初始化、当月 2 至 27 日、全厂唯一队列且已有控制限。
    明确 allow_queue_consumption 后核对样本和预计上下限。原生按工厂队列重算，不能指定新限值或原子锁定组合。
    确认后 execute_resource_change。未知用 reconcile_resource_change 核实，不重发。"""
    return await prepare(dict(kind='rpt_update',**locals()))


async def _shopfloor_review(reader,*args):
    from core.signature_channel import verified_channel
    try:
        with verified_channel():
            return encode(await reader(*args))
    except (TypeError,KeyError,AttributeError,ValueError,asyncio.TimeoutError):
        return encode(dict(complete=False,submitted=False,error='无法完整核对原生上下文，请检查对象、状态、权限和契约。'))


@mcp.tool
async def get_transaction_reversal_context(object_kind:Literal['container','resource'],object_id:str,object_name:str)->str:
    """只读核对容器或设备最后可冲销事务和全部关联主历史，不执行冲销。"""
    from tools.shopfloor_review import reversal
    return await _shopfloor_review(reversal,object_kind,object_id,object_name)


@mcp.tool
async def get_remote_start_context(container_id:str,container_name:str)->str:
    """只读核对本地容器的原工厂、当前工厂、开工历史及 RemoteStart 回显，不调用跨站开工。"""
    from tools.shopfloor_review import remote
    return await _shopfloor_review(remote,container_id,container_name)


@mcp.tool
async def get_inline_spc_context(definition_id:str,container_id:str,container_name:str)->str:
    """按采集定义版本 ID 和容器查询 InlineSPCTxn 图组各图的自动处置风险，不执行引擎。"""
    from tools.shopfloor_review import inline_spc
    return await _shopfloor_review(inline_spc,definition_id,container_id,container_name)


@mcp.tool
async def get_page_role_permissions(page_id:str,page_name:str,role_id:str,role_name:str)->str:
    """只读核对门户页面直接权限、模式及 AssignPermissions 角色候选，不修改角色。"""
    from tools.shopfloor_review import permissions
    return await _shopfloor_review(permissions,page_id,page_name,role_id,role_name)


@mcp.tool
async def prepare_model_transfer(action:Literal['export','import'],task_name:str,
        object_type:Literal['UOM','Operation','WorkCenter','Factory'],object_name:str,object_id:str,
        comments:str,import_set_name:str|None=None,import_set_id:StrictInt|None=None,
        allow_external_effects:StrictBool=False)->str:
    """准备单个建模对象的本地异步导出或从已完成的单项导入集新增 UOM。导出不生成文件。
    导入须指定集名和头 ID，不覆盖。明确 allow_external_effects 后准备，确认后 execute_resource_change。
    用 reconcile_resource_change 核对受理，get_export_import_progress 查看后续进度，未知不重发。"""
    return await prepare(dict(kind='model_transfer',**locals()))


@mcp.tool
async def prepare_signalr_broadcast(configuration_id:str,configuration_name:str,group_name:str,
        message:str,comments:str,allow_external_effects:StrictBool=False)->str:
    """准备向部署端允许的 SignalR 配置及指定组发送单条普通消息。禁止传地址、凭据或敏感数据。
    明确 allow_external_effects 并核对内容和接收组，确认后 execute_resource_change。无法撤回，未知不重发。"""
    return await prepare(dict(kind='broadcast',**locals()))


@mcp.tool
async def list_export_import_queue(task_type:Literal['export','import','import_set'],
        status:Literal['pending','running','failed','cancelled'],limit:StrictInt=20,
        before_header_id:StrictInt|None=None)->str:
    """按类型和状态查看本地任务及排队、持锁数量。每页 1 到 50 条。下一页传 next_before_header_id。
    控制前须用 get_export_import_progress 复查。此查询不会领取、解锁或更改任务。"""
    from tools.export_import_progress import queue_page
    try:
        return encode(await queue_page(task_type,status,limit,before_header_id))
    except (ValueError,TypeError,KeyError,AttributeError):
        return encode(dict(submitted=False,error='无法核对队列清单，请检查类型、状态、分页及查询权限。'))


@mcp.tool
async def prepare_export_import_control(action:Literal['stop','resume','restart'],task_name:str,
        task_type:Literal['export','import'],header_id:StrictInt,expected_update_gmt:str,comments:str,
        allow_async_control:StrictBool=False)->str:
    """先 get_export_import_progress 核对唯一任务，传原 LastUpdateDateGMT、整数头 ID 及原因。
    stop 请求停止持锁运行任务，resume 恢复已取消任务，restart 重启零进度失败任务。
    仅本人本地独立任务，排除导入集、远端目标及部分完成导入的再次处理。明确 allow_async_control，
    确认后 execute_resource_change，未知只用 reconcile_resource_change。停止不会回滚。"""
    return await prepare(dict(kind='export_control',**locals()))


@mcp.tool
async def get_export_import_progress(task_name:str,task_type:Literal['export','import','import_set'],
        header_id:StrictInt|None=None,include_import_item:StrictBool=False,
        include_control_context:StrictBool=False)->str:
    """只读核对本地导出、导入或导入集任务进度、队列、明细和日志计数。同名同类须提供整数 header_id。
    include_control_context=true 可核对本地控制候选，不调用控制事件。
    include_import_item=true 仅核对给定导入集头 ID 的单个新增 UOM 候选。
    不读取文件、凭据或日志正文，不停止、重启或删除任务。"""
    from tools.export_import_progress import progress
    try:
        data=await progress(task_name,task_type,header_id)
        if include_control_context:
            from tools.export_import_control import control_context
            data['control']=await control_context(task_name,task_type,int(data['header']['ExportImportHeaderId']),data)
        if include_import_item:
            from tools.shopfloor_exchange import import_set
            if task_type!='import_set' or header_id is None:
                raise ValueError('须指定导入集头 ID。')
            data['new_uom_candidate']=(await import_set(task_name,header_id))['item']
        return encode(data)
    except (ValueError,TypeError,KeyError,AttributeError):
        return encode(dict(submitted=False,error='不能稳定定位唯一任务，请核对名称、类型、头 ID 和本地记录后重查。'))


@mcp.tool
async def get_change_package_deployment(package_name:str,package_id:str)->str:
    """只读核对本地变更包、部署、目标交付明细及激活记录。不会领取工作或调用远端。"""
    from tools.package_deployment import context
    try:
        return encode(await context(package_name,package_id))
    except (ValueError,KeyError,TypeError) as exc:
        return encode(dict(error=str(exc),submitted=False))


@mcp.tool
async def prepare_change_package_deployment(action:Literal['deploy','reprocess','activate'],
        package_name:str,package_id:str,comments:str,allow_async_effects:StrictBool=False,
        target_system_id:str|None=None,workflow_id:str|None=None,workflow_revision:str|None=None,
        step_id:str|None=None,path_id:str|None=None,to_step_id:str|None=None,
        deployment_id:str|None=None,header_id:str|None=None,detail_ids:list[str]|None=None,
        source_system_name:str|None=None,package_import_name:str|None=None,
        import_name:str|None=None,import_set_name:str|None=None)->str:
    """先 get_change_package_deployment。deploy 指定唯一目标和流程版本、步骤、路径及下一步，导出并自动移站。
    reprocess 指定目标、部署、头和全部错误明细 ID，整头请求重新处理。activate 限本地已导入包，
    指定来源、原导入名、新导入名和导入集名，冲突中止。明确 allow_async_effects 后准备，
    确认后 execute_resource_change。受理不代表异步完成，未知只用 reconcile_resource_change。"""
    return await prepare(dict(kind='package_deployment',**locals()))


@mcp.tool
async def prepare_change_package_approval(action:Literal['route','cancel'],package_name:str,package_id:str,
        workflow_id:str,workflow_revision:str,step_id:str,path_id:str,to_step_id:str,target_system_id:str,
        approval_sheet_id:str,comments:str,approval_cycle_gmt:str|None=None,allow_notifications:StrictBool=False)->str:
    """变更包首次审批路由或撤销。先 get_change_package_context(include_approval=true)。
    撤销须原 approval_cycle_gmt。两者均可能自动移站、通知审批人，须明确 allow_notifications=true。
    确认后 execute_resource_change，未知用 reconcile_resource_change 核对，不可重发。不能代签或批准。"""
    return await prepare(dict(kind='package_approval',**locals()))


@mcp.tool
async def prepare_change_package_status(action:Literal['reopen','close','void'],package_name:str,package_id:str,
        workflow_id:str,workflow_revision:str,step_id:str,comments:str)->str:
    """准备当前责任人名下空变更包的状态变更。仅支持关闭后重开、打开时关闭或作废，须明确原因。
    不流转步骤、不部署。核对计划后 execute_resource_change 单次执行，再 reconcile_resource_change。"""
    return await prepare(dict(kind='package_status',**locals()))


@mcp.tool
async def prepare_business_process_move(action:Literal['standard','nonstandard','package_standard','package_nonstandard'],package_name:str,package_id:str,
        workflow_id:str,workflow_revision:str,from_step_id:str,to_step_id:str,path_id:str,comments:str='')->str:
    """准备当前责任人名下变更包在同一业务流程内向相邻步骤流转。仅无审批、锁、业务规则及部署关联的同状态步骤。
    空包用 standard 或 nonstandard。有直接成员的打开包用 package_standard 或 package_nonstandard 并注明原因。
    标准流转使用默认路径，非标准须指定其他已配置的相邻路径并注明原因。确认后 execute_resource_change，再 reconcile_resource_change。"""
    return await prepare(dict(kind='business_move',**locals()))


@mcp.tool
async def get_mfg_operation_comments(mfg_order_id:str,resource_id:str,workflow_step_id:str,limit:int=10)->str:
    """按工单、设备和流程步骤 ID 查询最近 1 至 50 条生产准备备注及 latest_history_id。"""
    from tools.mfg_operation import history
    try:
        return encode(await history(dict(locals()),limit))
    except (ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError) as exc:
        return encode(dict(error=str(exc) or '备注查询失败。'))


@mcp.tool
async def prepare_mfg_operation_comment(mfg_order_name:str,mfg_order_id:str,resource_name:str,resource_id:str,
        workflow_step_id:str,container_id:str,comments:str,expected_history_id:str|None=None)->str:
    """为当前工单、设备和流程步骤追加生产准备备注。container_id 仅用于核对在制关联。
    已有记录须传 get_mfg_operation_comments 返回的 latest_history_id 作为 expected_history_id。
    不清空备注。确认后 execute_resource_change 提交一次，reconcile_resource_change 核实。"""
    return await prepare(dict(kind='mfg_operation',**locals()))


@mcp.tool
async def prepare_resource_log_entry(resource_name:str, resource_instance_id:str, operator_log_name:str,
        operator_log_id:str, entry_type_name:str, entry:str)->str:
    """向已绑定独立设备的操作日志追加一条纯文本记录。提供原日志名和 ID、类型组直接成员名称及原文。
    不建日志定义、不附加文件。确认后 execute_resource_change，再 reconcile_resource_change 核实。"""
    return await prepare(dict(kind='operator_entry', **locals()))


@mcp.tool
async def get_resource_part_request(resource_name: str, resource_instance_id: str, request_order_id: str, include_physical: bool=False) -> str:
    """按明确设备名、设备ID及备件申请单ID回读单行物料申请的状态、物料ID、申请和分配数。include_physical=true 同时读取单条实物关联。不代表可执行。"""
    from tools.part_requests import read_order
    try:
        rid = identifier(resource_instance_id)
        device = await read_resource(name(resource_name), rid)
        if device['InstanceID'] != rid or device['Name'] != name(resource_name):
            raise ValueError('设备身份不一致。')
        return encode(dict(complete=True, resource_id=rid, **await read_order(rid,request_order_id,include_physical=include_physical)))
    except (ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as exc:
        return encode(dict(complete=False,error=str(exc)))


@mcp.tool
async def prepare_part_lifecycle(action:Literal['create','setup','scrap'], part_name:str,
        material_name:str, material_revision:str, quantity:Annotated[int,Field(strict=True,ge=1,le=2147483647)],
        part_id:str|None=None, factory_name:str|None=None, comments:str='')->str:
    """准备 Shopfloor 零件创建、设置或部分报废。create 提供新名称、工厂和初始数。
    setup、scrap 传原零件 ID 和固定产品版本。setup 设置同产品的新总量，不挂装设备。
    scrap 填报废数，须留正余额，comments 明确原因。确认后 execute_resource_change，随后 reconcile_resource_change。"""
    return await prepare(dict(kind='part_lifecycle', **locals()))


@mcp.tool
async def prepare_resource_part_request(
    action: Literal['create','acknowledge','assign','update','cancel','cancel_acknowledge','issue','complete'],
    resource_name: str, resource_instance_id: str, request_order_name: str | None = None,
    request_order_id: str | None = None, material_name: str | None = None, material_revision: str | None = None,
    quantity: Annotated[int, Field(strict=True, ge=1, le=2147483647)] | None = None,
    request_type: Annotated[int, Field(strict=True, ge=0, le=2147483647)] | None = None,
    numbering_rule_name: str | None = None, comments: str = '', part_name:str|None=None, part_id:str|None=None,
) -> str:
    """准备独立设备单行备件申请。create 指定现场申请类型码和编号规则，其余动作指定原申请名及ID。
    create、update 指定物料产品名、固定版本、申请总数，assign 指定同一物料版本和首次分配数。
    acknowledge 为申请确认，cancel 须在 comments 填原因，cancel_acknowledge 为取消确认。
    issue 领用、complete 完结须提供原设备与申请、part_name、part_id、物料固定版本和全量分配数。禁止自动完结。确认后 execute_resource_change，随后 reconcile_resource_change。"""
    if action in ('issue','complete'):
        if request_type is not None or numbering_rule_name is not None:
            return encode(dict(submitted=False,error='领用和完结沿用原申请类型与编号。'))
        return await prepare(dict(kind='part_fulfilment', **locals()))
    if part_name is not None or part_id is not None:
        return encode(dict(submitted=False,error='仅领用和完结接受零件实物参数。'))
    return await prepare(dict(kind='part_request', **locals()))


@mcp.tool
async def prepare_resource_repair(
    action: Literal['create', 'assign', 'acknowledge', 'clock_on', 'clock_off', 'complete', 'progress', 'cancel'],
    resource_name: str, resource_instance_id: str | None = None,
    job_model_name: str | None = None, numbering_rule_name: str | None = None,
    job_order_name: str | None = None, job_order_instance_id: str | None = None, technician_name: str | None = None,
    symptom_code: str | None = None, cause_code: str | None = None, repair_code: str | None = None, comments: str = '',
    to_stage_name: str | None = None,
    to_stage_sequence: Annotated[int, Field(strict=True, ge=0, le=2147483647)] | None = None,
) -> str:
    """准备独立设备维修开单、派工、接单、计时、完工、阶段推进或取消。开单指定模型和编号规则，其他动作指定维修单。progress 按模型允许的 to_stage_name 和 to_stage_sequence 推进。cancel 在 comments 写明取消原因。两者须先停止计时，确认后用 execute_resource_change，再用 reconcile_resource_change 核实。"""
    return await prepare(dict(kind='repair_job', **locals()))

async def prepare(args):
    try:
        if args['kind']!='master': args['_marker']='MCP-RES:'+uuid.uuid4().hex
        snap=await asyncio.wait_for(build(args),90)
        return encode(plans.save(snap,args))
    except (ValueError,TypeError,KeyError,AttributeError,asyncio.TimeoutError) as exc:
        return encode({'submitted':False,'executable':False,'error':str(exc) or '资源准备超时。'})


@mcp.tool
async def prepare_resource_change(action: Literal['create','update'], resource_name: str,
    changes: Annotated[dict, Field(description='设备基本资料与明确引用；可用性须用独立原生设置事务。',json_schema_extra=MASTER_SCHEMA)], resource_instance_id: str | None=None) -> str:
    """只读准备设备主数据新建/修改。支持描述、备注、厂商型号/序列号、别名、连接名称、配方模式、clearance_level及factory/resource_type/resource_family/maintenance_class/status_model/vendor明确名称引用。运行状态、吞吐计数和设置不通过建模直接修改；新建后用get_resource_operational_state核实原生初始状态。不修改冻结/层级/零件或删除设备。"""
    return await prepare(dict(kind='master',action=action,resource_name=resource_name,resource_instance_id=resource_instance_id,changes=changes))


@mcp.tool
async def get_maintenance_class_activation(maintenance_class_name:str, maintenance_class_id:str,
        maintenance_req_name:str,maintenance_req_revision:str,
        maintenance_req_kind:Literal['date','recurring_date','throughput']='date')->str:
    """只读核对维护类指定版本保养要求及全部成员，限 1 至 50 台独立设备。返回 resource_ids 供逐项确认。"""
    from tools.resource_extensions import resolve_class
    try:
        cls,req,scope = await resolve_class(locals(),[])
        return encode(dict(complete=True,maintenance_class=cls,requirement=req,**scope))
    except (ValueError,KeyError,TypeError,AttributeError,TimeoutError) as exc:
        return encode(dict(complete=False,error=str(exc)))


@mcp.tool
async def prepare_resource_class_activation(maintenance_class_name:str,maintenance_class_id:str,
        maintenance_req_name:str,maintenance_req_revision:str,activated:Annotated[bool,Field(strict=True)],
        resource_ids:Annotated[list[str],Field(min_length=1,max_length=50)],
        maintenance_req_kind:Literal['date','recurring_date','throughput']='date',comments:str='')->str:
    """准备整类保养要求启停。必须提供 get_maintenance_class_activation 核实的完整设备 ID 清单。
    不改变设备可用性。确认全类影响后 execute_resource_change，再 reconcile_resource_change 核实。"""
    return await prepare(dict(kind='class_activation',**locals()))


@mcp.tool
async def prepare_resource_hv_setup(resource_name:str,resource_instance_id:str,
        device_id:Annotated[int,Field(strict=True,ge=0,le=2147483647)],
        mc_id:Annotated[int,Field(strict=True,ge=0,le=2147483647)],
        slot:Annotated[int,Field(strict=True,ge=0,le=2147483647)],
        sub_slot:Annotated[int,Field(strict=True,ge=0,le=2147483647)],
        component_id:str,component_name:str,lot_no:str,product_name:str,product_revision:str,comments:str='')->str:
    """为启用 HV 追溯的独立设备准备首次单槽组件上料。明确设备和机台编号、槽位、组件、批号与固定产品版本。
    不覆盖原配置，不发料。确认后 execute_resource_change，再 reconcile_resource_change 核实。"""
    return await prepare(dict(kind='hv_setup',**locals()))


@mcp.tool
async def prepare_resource_activation(resource_name: str, maintenance_req_name: str, maintenance_req_revision: str, activated: bool, maintenance_req_kind: Literal['date','recurring_date','throughput']='date', resource_instance_id: str | None=None, comments: str='') -> str:
    """为一个独立设备准备明确版本保养要求的直接启用或停用计划。ResourceActivation 启用时建立直接关联，停用时移除关联。按 date、recurring_date 或 throughput 选择现有定义。维护类继承关联由独立配置管理。"""
    return await prepare(dict(kind='activation',**locals()))


@mcp.tool
async def prepare_resource_setup(resource_name: str, availability: Annotated[int,Field(strict=True,ge=1,le=2)], setup_name: str='', setup_revision: str='', product_name: str='', product_revision: str='', run: str | None=None, status_code: str='', status_reason: str='', transition: bool=False, resource_instance_id: str | None=None, comments: str='') -> str:
    """准备设备设置/可用性变更，availability=1Up/2Down；明确Setup/产品版本、运行批号及状态/原因可选，省略时保留已核实当前Setup/产品/Run。transition=true使用ResourceSetupTransition，须设备已配置状态模型且明确目标状态码，不绕过转换规则。"""
    return await prepare(dict(kind='setup',**locals()))


@mcp.tool
async def prepare_resource_throughput(resource_name: str, quantity: Annotated[float,Field(strict=True,gt=0,allow_inf_nan=False)], unit_name: str, quantity2: Annotated[float,Field(strict=True,gt=0,allow_inf_nan=False)] | None=None, unit2_name: str='', product_name: str='', product_revision: str='', mfgorder_name: str='', resource_instance_id: str | None=None, comments: str='') -> str:
    """准备独立设备ResourceThruput本次数量，不代替容器报工/移动或工单完工。明确主单位；副数量与副单位一起提供，不换算。产品须明确版本或已在设备设置中核实。仅Up独立设备，执行后按唯一标记和实际持久吞吐历史核实。"""
    return await prepare(dict(kind='throughput',**locals()))


@mcp.tool
async def prepare_resource_collection(resource_name: str, definition_name: str, definition_revision: str, values: dict, collection_kind: Literal['user','point']='user', resource_instance_id: str | None=None, comments: str='') -> str:
    """准备CollectResourceData设备采集，不需要容器。user值为{点名:值}；明确采集定义版本，校验类型/必填和原生回显。point分组在本环境提交不保存样本历史，执行门禁关闭，不自动转换。只读准备；不推断质量，不覆盖MES限值/签名。"""
    return await prepare(dict(kind='collection',**locals()))


@mcp.tool
async def get_resource_operational_state(resource_name: str, resource_instance_id: str | None=None) -> str:
    """只读核对设备持久身份、ProductionStatus、主副吞吐累计/单位及维护要求激活关系；保留null原值，不把Up当作全部生产就绪或维护完成。"""
    try:
        resource=await read_resource(resource_name,resource_instance_id); state=await operational(resource)
        return encode({'complete':True,'resource':{'name':resource['Name'],'instance_id':resource['InstanceID']},'state':state,'maintenance':await maintenance_rows(resource['InstanceID']),
                       'throughput_units_known':bool(state.get('UOMId')),
                       'note':'设备可用性、维护要求激活和实际维护完成分别展示；不自动判断可生产。累计计数字段的单位可能为空，请按吞吐历史逐条核对单位，不推断换算。'})
    except (ValueError,TypeError,KeyError) as exc: return encode({'complete':False,'error':str(exc)})


async def history_headers(rid, marker=None, offset=0, limit=20):
    rid=identifier(rid)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100: raise ValueError('offset>=0，limit=1..100。')
    clause=f"ResourceId='{rid}'"
    if marker is not None:
        if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}(?: .{0,180})?',marker,re.DOTALL): raise ValueError('历史关联标记无效。')
        clause="Comments=N'"+marker.replace("'","''")+"'"
    return await query_rows('SELECT HistoryMainlineId,HistoryId,TxnId,ResourceId,TxnTypeName,TxnServiceName,TxnParentTypeName,'
        'ReversalStatus,Comments,TxnDate,TxnDateGMT FROM HistoryMainline WHERE '+clause+
        f' ORDER BY TxnDateGMT DESC,HistoryMainlineId OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY')


@mcp.tool
async def get_resource_history(resource_name: str, resource_instance_id: str | None=None, offset: int=0, limit: int=20) -> str:
    """分页只读设备直接原生事务历史，保留事务ID、类型及本地/GMT原时间。不是派生子设备历史全集；激活事务可能以维护要求为主对象，请用原计划核实。"""
    try:
        resource=await read_resource(resource_name,resource_instance_id); rows=await history_headers(resource['InstanceID'],offset=offset,limit=limit)
        if any(r.get('ResourceId')!=resource['InstanceID'] for r in rows): raise ValueError('设备历史身份不符。')
        return encode({'complete':offset==0 and len(rows)<=limit,'rows':rows[:limit],'has_more':len(rows)>limit,'next_offset':offset+limit if len(rows)>limit else None,'page_complete':True})
    except (ValueError,TypeError,KeyError) as exc: return encode({'complete':False,'error':str(exc)})


def page_args(txn_id,offset,limit):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100: raise ValueError('offset>=0，limit=1..100。')
    return " AND m.TxnId='"+identifier(txn_id)+"'" if txn_id is not None else ''


@mcp.tool
async def get_resource_throughput_history(resource_name: str, resource_instance_id: str | None=None, txn_id: str | None=None, offset: int=0, limit: int=20) -> str:
    """分页读取设备原生吞吐明细，含每次主副数量/单位ID、产品/Setup/Run、事务ID和GMT原时间。不同单位不直接累计；不是容器/工单完成数量。"""
    try:
        clause=page_args(txn_id,offset,limit); resource=await read_resource(resource_name,resource_instance_id); rid=identifier(resource['InstanceID'])
        rows=await query_rows('SELECT t.ResourceThruputHistoryId,t.HistoryMainlineId,t.HistoryId,t.TxnId,t.ResourceId,t.ProductId,t.SetupId,t.Run,'
            't.Qty,t.Qty2,t.UOMId,t.UOM2Id,t.MfgOrderId,m.TxnDate,m.TxnDateGMT,m.Comments,m.ReversalStatus FROM ResourceThruputHistory t '
            'JOIN HistoryMainline m ON t.HistoryMainlineId=m.HistoryMainlineId AND t.TxnId=m.TxnId AND t.HistoryId=m.HistoryId '
            f"WHERE m.ResourceId='{rid}' AND t.ResourceId='{rid}' AND m.TxnTypeName='ResourceThruput'"+clause+
            f' ORDER BY m.TxnDateGMT DESC,t.ResourceThruputHistoryId OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY')
        if any(row.get('ResourceId')!=rid or txn_id is not None and row.get('TxnId')!=txn_id for row in rows): raise ValueError('设备吞吐历史身份不符。')
        return encode({'complete':offset==0 and len(rows)<=limit,'page_complete':True,'rows':rows[:limit],
                       'has_more':len(rows)>limit,'next_offset':offset+limit if len(rows)>limit else None,'note':'逐条记录原单位；不换算或直接相加不同单位。'})
    except (ValueError,TypeError,KeyError) as exc: return encode({'complete':False,'error':str(exc)})


@mcp.tool
async def get_resource_collection_history(resource_name: str, resource_instance_id: str | None=None, txn_id: str | None=None, offset: int=0, limit: int=20) -> str:
    """分页读取设备普通UserDataCollection采集点实际历史值、类型、定义/点ID、限值和事务ID。不返回质量结论；空页不证明提交失败，不支持未落账的分组资源样本。"""
    try:
        clause=page_args(txn_id,offset,limit); resource=await read_resource(resource_name,resource_instance_id); rid=identifier(resource['InstanceID'])
        rows=await query_rows('SELECT d.DataPointHistoryDetailId,d.DataPointId,d.DataCollectionDefId,d.DataType,d.DataName,d.DataValue,d.UOMId,'
            'd.LowerLimit,d.UpperLimit,d.IsLimitViolation,d.IsLimitOverride,d.IsRequired,d.TxnId,d.HistoryId,p.HistoryMainlineId,m.ResourceId,m.TxnDate,m.TxnDateGMT,m.ReversalStatus '
            'FROM DataPointHistoryDetail d JOIN DataPointHistory p ON d.DataPointHistoryId=p.DataPointHistoryId AND d.TxnId=p.TxnId AND d.HistoryId=p.HistoryId '
            'JOIN HistoryMainline m ON p.HistoryMainlineId=m.HistoryMainlineId AND p.TxnId=m.TxnId AND p.HistoryId=m.HistoryId '
            f"WHERE m.ResourceId='{rid}' AND m.TxnTypeName='CollectResourceData'"+clause+
            f' ORDER BY m.TxnDateGMT DESC,d.DataPointHistoryDetailId OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY')
        if any(row.get('ResourceId')!=rid or txn_id is not None and row.get('TxnId')!=txn_id for row in rows): raise ValueError('设备采集历史身份不符。')
        return encode({'complete':offset==0 and len(rows)<=limit,'page_complete':True,'rows':rows[:limit],'quality_verdict':None,
                       'has_more':len(rows)>limit,'next_offset':offset+limit if len(rows)>limit else None})
    except (ValueError,TypeError,KeyError) as exc: return encode({'complete':False,'error':str(exc)})


async def verify(snap,outcome):
    if snap['kind']=='mfg_operation':
        from tools.mfg_operation import receipt
        return await receipt(snap)
    if snap['kind'] in ('model_transfer','broadcast'):
        from tools.shopfloor_exchange import receipt
        return await receipt(snap,outcome)
    if snap['kind']=='export_control':
        from tools.export_import_control import receipt
        return await receipt(snap,outcome)
    if snap['kind']=='rpt_update':
        from tools.rpt_limits import receipt
        return await receipt(snap)
    if snap['kind']=='package_deployment':
        from tools.package_deployment import receipt
        return await receipt(snap)
    if snap['kind']=='package_approval':
        from tools.package_approval import receipt
        return await receipt(snap)
    if snap['kind']=='package_maintenance':
        from tools.package_maintenance import receipt
        return await receipt(snap)
    if snap['kind']=='package_status_batch':
        from tools.package_status_batch import receipt
        return await receipt(snap)
    if snap['kind']=='package_status':
        from tools.package_status import receipt
        return await receipt(snap)
    if snap['kind'] in ('activity_checklist','business_move'):
        from tools.business_execution import receipt
        return await receipt(snap)
    if snap['kind'] in ('hv_setup','class_activation'):
        from tools.resource_extensions import receipt
        return await receipt(snap,outcome)
    if snap['kind'] in ('part_lifecycle','part_fulfilment'):
        from tools.part_lifecycle import receipt
        return await receipt(snap)
    if snap['kind']=='operator_entry':
        from tools.operator_log_entries import receipt
        return await receipt(snap)
    if snap['kind'] == 'part_request':
        from tools.part_requests import receipt
        return await receipt(snap)
    if snap['kind'] == 'repair_job':
        from tools.repair_jobs import receipt
        return await receipt(snap)
    resource=await read_resource(snap['name'],snap.get('resource_id'))
    if snap['kind']=='master':
        reply=outcome.get('response',{}); ack=200<=outcome.get('http_status',0)<300 and isinstance(reply,dict) and not reply.get('error') and not reply.get('ErrorCode') and isinstance(reply.get('value'),str) and snap['name'] in reply['value']
        match=matches(snap['expected'],stable(resource))
        return {'verified_success':bool(ack and match),'response_acknowledged':bool(ack),'configuration_matches':match,'readback':resource}
    rid=identifier(snap['resource_id']); service=snap['service']; body=snap['body']
    if service=='ResourceActivation':
        # This service records assignments/MaintenanceStatus, not HistoryMainline.
        # A lost response must never be inferred successful from the same state.
        reply=outcome.get('response',{})
        ack=(200<=outcome.get('http_status',0)<300 and isinstance(reply,dict) and not reply.get('error') and not reply.get('ErrorCode')
             and isinstance(reply.get('value'),str) and reply['value'].startswith('Resource Activation completed '))
        assigned=await maintenance_rows(rid,snap['maintenance_req_id'])
        match=len(assigned)<=1 and bool(assigned)==snap['expected']['activated']
        if assigned:
            a=assigned[0]
            match=match and a.get('ParentId')==rid and a.get('ResourceId')==rid and a.get('MaintenanceReqId')==snap['maintenance_req_id']
            identifier(a.get('AssignedMaintReqId'));identifier(a.get('MaintenanceStatusId'));identifier(a.get('LastRevTxnId'))
            if any(old.get('AssignedMaintReqId')==a['AssignedMaintReqId'] for old in snap['maintenance_before']): match=False
        return {'verified_success':bool(ack and match),'response_acknowledged':bool(ack),'assignment_matches':bool(match),
                'verification_basis':'native_success_ack_and_maintenance_assignment_readback','history_mainline_recorded':False,
                'evidence':{'maintenance':assigned,'request_comments':body['comments']}}
    headers=await history_headers(rid,body['comments'],limit=2)
    if len(headers)!=1: raise ValueError('唯一标记未匹配唯一已提交原生主历史，继续unknown。')
    h=headers[0]
    for f in ('HistoryMainlineId','HistoryId','TxnId'): identifier(h.get(f))
    if h.get('Comments')!=body['comments'] or h.get('TxnTypeName')!=service or h.get('TxnServiceName')!=service or h.get('TxnParentTypeName') or sql_number(h.get('ReversalStatus'),'冲销状态',integer=True)!=1:
        raise ValueError('原生历史服务/标记/冲销状态不符。')
    if service!='ResourceActivation' and h.get('ResourceId')!=rid: raise ValueError('原生主历史设备不符。')
    mid=h['HistoryMainlineId']; txn=h['TxnId']; hid=h['HistoryId']; evidence={'header':h}
    if service == 'CompleteMaintenance':
        current = await assigned_completion(rid, body['maintenanceReq']['instanceId'],
                                            **({'include_job': True} if snap.get('native_preview') else {}))
        before = snap['before']
        if (current.get('MaintenanceStatusId') != before['MaintenanceStatusId']
                or current.get('LastRevTxnId') != txn or not current.get('MaintCompletionDateGMT')
                or current['MaintCompletionDateGMT'] == before.get('MaintCompletionDateGMT')):
            raise ValueError('维护完成时间和持久维护状态未与原事务绑定。')
        if snap.get('native_preview'):
            details = await query_rows(
                'SELECT TOP 2 CompleteMaintenanceHistoryId,HistoryMainlineId,HistoryId,TxnId,ForceMaintenance,ResetAll '
                f"FROM CompleteMaintenanceHistory WHERE HistoryMainlineId='{mid}'")
            if (len(details) != 1 or details[0].get('HistoryMainlineId') != mid or details[0].get('HistoryId') != hid
                    or details[0].get('TxnId') != txn or sql_boolean(details[0].get('ForceMaintenance'), '保养历史强制标志')
                    or sql_boolean(details[0].get('ResetAll'), '保养历史批量完成标志')
                    or current.get('JobId') or current.get('ActivationDateGMT') != before.get('ActivationDateGMT')):
                raise ValueError('保养完成历史或维护关联与原计划不符。')
            identifier(details[0].get('CompleteMaintenanceHistoryId'))
            evidence['detail'] = details[0]
        return {'verified_success': True, 'verification_basis': 'native_history_and_maintenance_status',
                'evidence': {**evidence, 'maintenance': current}}
    if service=='ResourceActivation':
        assigned=await maintenance_rows(rid,snap['maintenance_req_id'])
        if len(assigned)>1 or bool(assigned)!=snap['expected']['activated']: raise ValueError('维护要求启停状态未与请求匹配。')
        evidence['maintenance']=assigned
    elif service in ('ResourceSetup','ResourceSetupTransition'):
        rows=await query_rows('SELECT ResourceStatusHistoryId,HistoryMainlineId,HistoryId,TxnId,Availability,ResourceStatusCodeId,'
            'ResourceStatusReasonCodeId,ResourceState,SetupId,ProductId,Run FROM ResourceStatusHistory '
            f"WHERE HistoryMainlineId='{mid}' AND TxnId='{txn}'")
        if len(rows)!=1: raise ValueError('资源设置历史不唯一。')
        row=rows[0]
        if row.get('HistoryId')!=hid or row.get('TxnId')!=txn or row.get('HistoryMainlineId')!=mid: raise ValueError('设置历史因果链不符。')
        for field,wanted in snap['expected'].items():
            actual=row.get({'StatusId':'ResourceStatusCodeId','ReasonId':'ResourceStatusReasonCodeId'}.get(field,field))
            if field in ('Availability','ResourceState'): actual=sql_number(actual,field,integer=True)
            if actual!=wanted: raise ValueError('设置持久历史不符：'+field)
        current=await operational(resource)
        for field,wanted in snap['expected'].items():
            actual=current.get(field)
            if field in ('Availability','ResourceState'): actual=sql_number(actual,field,integer=True)
            if actual!=wanted: raise ValueError('设备当前设置回读不符：'+field)
        evidence.update(detail=row,current_state=current)
    elif service=='ResourceThruput':
        rows=await query_rows('SELECT ResourceThruputHistoryId,HistoryMainlineId,HistoryId,TxnId,ResourceId,ProductId,SetupId,Run,Qty,Qty2,UOMId,UOM2Id,MfgOrderId '
            f"FROM ResourceThruputHistory WHERE HistoryMainlineId='{mid}' AND TxnId='{txn}'")
        if len(rows)!=1 or rows[0].get('ResourceId')!=rid: raise ValueError('实际设备吞吐历史不唯一/身份不符。')
        row=rows[0]
        if row.get('HistoryId')!=hid or row.get('TxnId')!=txn or row.get('HistoryMainlineId')!=mid: raise ValueError('吞吐历史因果链不符。')
        for field,wanted in snap['expected'].items():
            if field in ('Qty','Qty2'):
                if Decimal(str(sql_number(row.get(field),field)))!=Decimal(str(wanted)): raise ValueError('实际设备吞吐数量不符。')
            elif row.get(field)!=wanted: raise ValueError('实际设备吞吐引用不符：'+field)
        evidence.update(detail=row,current_state=await operational(resource))
    elif service=='CollectResourceData':
        evidence['details']=await verify_collection_history(snap,h)
    return {'verified_success':True,'history_matches':True,'evidence':evidence}


async def verify_collection_history(snap,h):
    from tools.collection_reconciliation import same_value
    mid=identifier(h['HistoryMainlineId']); txn=identifier(h['TxnId']); hid=identifier(h['HistoryId']); did=identifier(snap['definition_id'])
    body=snap['body']; ck=snap['collection_kind']
    if ck=='user':
        rows=await query_rows('SELECT TOP 201 d.DataPointHistoryDetailId,d.DataPointId,d.DataCollectionDefId,d.DataType,d.DataValue,d.TxnId,d.HistoryId,'
            'p.HistoryMainlineId FROM DataPointHistoryDetail d JOIN DataPointHistory p ON d.DataPointHistoryId=p.DataPointHistoryId AND d.TxnId=p.TxnId AND d.HistoryId=p.HistoryId '
            f"WHERE p.HistoryMainlineId='{mid}' AND d.TxnId='{txn}'")
        expected={r['dataPoint']['instanceId']:r['dataValue'] for r in body['parametricData']['dataPointDetails']}
        key=lambda r:r['DataPointId']; types={c['point_instance_id']:c['data_type'] for c in snap['validation']['checks']}
    else:
        rows=await query_rows('SELECT TOP 1001 s.DPCollectionSampleHistoryId,s.CellName,s.DataValue,s.TxnId,s.HistoryId,p.PointId,p.DataType,g.GroupId,'
            'h.DataPointCollectionId AS DataCollectionDefId,h.HistoryMainlineId FROM DPCollectionSampleHistory s '
            'JOIN DPCollectionPointHistory p ON s.DPCollectionPointsHistoryId=p.DPCollectionPointHistoryId AND s.TxnId=p.TxnId '
            'JOIN DPCollectionGroupHistory g ON p.DPCollectionGroupHistoryId=g.DPCollectionGroupHistoryId AND p.TxnId=g.TxnId '
            'JOIN CollectDataPointsHistory h ON g.CollectDataPointsHistoryId=h.CollectDataPointsHistoryId AND g.TxnId=h.TxnId '
            f"WHERE h.HistoryMainlineId='{mid}' AND s.TxnId='{txn}'")
        expected={(g['group']['instanceId'],p['point']['instanceId'],s['cellName']):s['dataValue'] for g in body['parametricData']['dpCollectionGroups'] for p in g['serviceDetails'] for s in p['samples']}
        key=lambda r:(r['GroupId'],r['PointId'],r['CellName']); types={c['point_instance_id']:c['data_type'] for c in snap['validation']['checks']}
    if len(rows)!=len(expected): raise ValueError('资源采集持久点/样本数量不符。')
    checks={c['point_instance_id']:c for c in snap['validation']['checks']}
    got={}
    for row in rows:
        k=key(row); pid=row.get('DataPointId',row.get('PointId')); kind=sql_number(row.get('DataType'),'采集数据类型',integer=True)
        if k in got or k not in expected or row.get('TxnId')!=txn or row.get('HistoryId')!=hid or row.get('HistoryMainlineId')!=mid or row.get('DataCollectionDefId')!=did or kind!=types.get(pid):
            raise ValueError('资源采集历史身份/事务/类型不符。')
        if not same_value(expected[k],row.get('DataValue'),kind,checks.get(pid)): raise ValueError('实际采集值不符。')
        got[k]=row
    return rows
