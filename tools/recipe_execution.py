"""Explicit batch instruction or first no-tracking recipe dispense."""
from typing import Literal

from pydantic import StrictBool, StrictInt
from core.modeling_payload import normalize_modeling_payload
from tools import mcp, production_reporting as p
from tools.component_corrections import native_contract
from tools.component_defects import identifier
from tools.component_issue_plans import ensure_no_unresolved_material
from tools.container_changes import native
from tools.quality_plans import wire_matches
from tools.shopfloor_relocation import prepare

SERVICES = {'instruction':'ExecuteRecipeTask','dispense':'RecipeDispense'}


def num(value):
    return p.sql_number(value,'配方状态或版本',integer=True)


def flags(row,*names):
    if any(p.sql_boolean(row[k],k) for k in names):
        raise ValueError('冻结、自动推进、替代或手动覆盖配置不支持。')


async def one(sql):
    rows = await p.query_rows(sql)
    if len(rows)!=1:
        raise ValueError('配方对象、需求或历史未唯一定位。')
    return rows[0]


async def container(cid):
    cid = identifier(cid)
    row = await one("SELECT TOP 2 c.ContainerId,c.ContainerName,c.BatchId,c.BatchStatus,c.MasterRecipeId,"
        "c.Status,c.CurrentHoldCount,c.CurrentStatusId,c.ChangeCount,c.ProductId,c.UOMId,c.ProductionComplete,"
        "s.SpecId,s.WorkflowStepId,s.CurrentStepPass,s.InProcess,s.InRework,s.ChangeCount AS StatusVersion,"
        "s.InitialRecipeListId,s.LastCompletedTaskId FROM Container c JOIN CurrentStatus s "
        f"ON c.CurrentStatusId=s.CurrentStatusId WHERE c.ContainerId='{cid}'")
    if (row['ContainerId']!=cid or num(row['Status'])!=1 or num(row['CurrentHoldCount'])
            or not p.sql_boolean(row['InProcess'],'在制') or not row['ContainerName']):
        raise ValueError('容器未进站、已挂起或状态不匹配。')
    flags(row,'ProductionComplete','InRework')
    identifier(row['CurrentStatusId'])
    identifier(row['WorkflowStepId'])
    return row


async def recipe(a):
    bid,cid = identifier(a['batch_id']),identifier(a['container_instance_id'])
    mid,lid,tid,sid = [identifier(a[k]) for k in ('master_recipe_id','recipe_list_id','task_id','spec_id')]
    for key in {bid,cid}:
        p.ensure_no_unresolved_throughput(key)
        p.ensure_no_unresolved_collection(key)
        p.ensure_no_unresolved_quality(key)
        ensure_no_unresolved_material(key)
    batch = await container(bid)
    target = batch if bid==cid else await container(cid)
    if (target['ContainerName']!=a['container_name'] or batch['ContainerName']!=a['batch_name']
            or batch['MasterRecipeId']!=mid or num(batch['BatchStatus'])!=2 or target['SpecId']!=sid
            or batch['SpecId']!=sid or batch['InitialRecipeListId'] not in (None,'',lid)
            or target['InitialRecipeListId'] not in (None,'',lid)
            or target['LastCompletedTaskId'] or batch['LastCompletedTaskId']):
        raise ValueError('须为加工中批次及当前规范下首次任务。')
    config = await one("SELECT TOP 2 m.MasterRecipeId,m.Revision AS MasterRev,m.ChangeCount AS MasterVersion,"
        "m.IsFrozen AS MasterFrozen,m.Status AS MasterStatus,m.PrinterLabelDefinitionId,"
        "l.RecipeListId,l.Revision AS ListRev,l.ChangeCount AS ListVersion,l.IsFrozen AS ListFrozen,"
        "l.Status AS ListStatus,l.PrerequisiteTaskListId,l.ScalesId,l.TargetContainerProductId,l.TargetContainerUOMId,"
        "s.SpecId,s.SpecRevision AS SpecRev,s.ChangeCount AS SpecVersion,s.Status AS SpecStatus,s.IsFrozen AS SpecFrozen,"
        "d.MasterRecipeDetailId,d.ChangeCount,d.IsFrozen FROM MasterRecipeDetail d "
        "JOIN MasterRecipe m ON m.MasterRecipeId=d.MasterRecipeId JOIN RecipeList l ON l.RecipeListId=d.TaskListId "
        f"JOIN Spec s ON s.SpecId=d.SpecId WHERE d.MasterRecipeId='{mid}' AND d.SpecId='{sid}'")
    flags(config,'MasterFrozen','ListFrozen','SpecFrozen','IsFrozen')
    if (config['MasterRecipeId']!=mid or config['RecipeListId']!=lid or config['SpecId']!=sid
            or any(num(config[k])!=1 for k in ('MasterStatus','ListStatus','SpecStatus'))
            or any(not config[k] for k in ('MasterRev','ListRev','SpecRev'))
            or config['PrinterLabelDefinitionId'] or config['PrerequisiteTaskListId'] or config['ScalesId']):
        raise ValueError('仅支持固定生效配方、唯一清单、无前置清单和自动打印或秤配置。')
    ref = lambda key,rev: dict(instanceId=key,revision=config[rev],useROR=False)
    body = dict(container=dict(name=a['container_name'],instanceId=cid),spec=ref(sid,'SpecRev'),
                printLabels=False,comments=p.receipt_comments(a))
    before = dict(batch=batch,target=target,config=config)
    listing = ref(lid,'ListRev')
    master = ref(mid,'MasterRev')
    if a['action']=='instruction':
        if (bid!=cid or type(a['passed']) is not bool or any(a[k] is not None for k in
                ('material_id','product_id','uom_id','quantity'))):
            raise ValueError('批次指令须明确通过或失败，不能同时称配。')
        task = await one("SELECT TOP 2 TaskItemId,TaskItemName,TaskListId,CDOTypeId,ChangeCount,TaskType,"
            "TaskUsage,IsFrozen,AdvanceToNextTask,MaxIterations,Instruction,ESigRequirementId,TrainingReqGroupId,"
            "DocumentSetId,DataCollectionDefId,DataCollectionDefBaseId,ComputationId,TransactionPageId "
            f"FROM TaskItem WHERE TaskListId='{lid}'")
        flags(task,'IsFrozen','AdvanceToNextTask')
        if (task['TaskItemId']!=tid or task['TaskListId']!=lid or num(task['CDOTypeId'])!=7262
                or num(task['TaskType'])!=3 or num(task['TaskUsage'])!=2 or num(task['MaxIterations'])!=1
                or any(task[k] for k in ('ESigRequirementId','TrainingReqGroupId','DocumentSetId',
                    'DataCollectionDefId','DataCollectionDefBaseId','ComputationId','TransactionPageId'))
                or await p.query_rows(f"SELECT TOP 1 TaskItemId FROM TaskItemPrerequisiteTask WHERE TaskItemId='{tid}'")
                or await p.query_rows(f"SELECT TOP 1 RecipeItemId FROM RecipeItem WHERE RecipeListId='{lid}'")
                or await p.query_rows("SELECT TOP 1 TaskId FROM ContainerCompletedTask WHERE CurrentStatusId="
                                      f"'{batch['CurrentStatusId']}' AND TaskId='{tid}'")):
            raise ValueError('仅支持无附加动作、未执行的单项批次指令。')
        before['task'] = task
        body.update(electronicProcedure=master,taskList=listing,task=dict(instanceId=tid,name=task['TaskItemName']),
                    step=dict(instanceId=batch['WorkflowStepId']),completeTaskForBatch=False)
        body['pass'] = a['passed']
    else:
        if (bid==cid or target['BatchId']!=bid or a['passed'] is not None
                or config['TargetContainerProductId']!=identifier(target['ProductId'])
                or config['TargetContainerUOMId']!=identifier(target['UOMId'])
                or type(a['quantity']) is not int or not 1<=a['quantity']<=2147483647):
            raise ValueError('称配须明确原批次下目标容器及正整数数量。')
        line = await material(a)
        before['material'] = line
        product = dict(instanceId=a['product_id'],revision=line['ProductRev'],useROR=False)
        actual = dict(product=product,toContainer=body['container'],qtyIssued=a['quantity'],
                      isAutoWeightEntry=False,manualOverride=False)
        detail = dict(bomLineItem=dict(instanceId=a['material_id'],name=line['RecipeMaterialListItemName']),
                      product=product,uom=dict(instanceId=a['uom_id']),issueControl=5,
                      qtyRequired=a['quantity'],actualQtyIssued=a['quantity'],actuals=[actual])
        body.update(batch=dict(instanceId=bid,name=a['batch_name']),masterRecipe=master,recipeList=listing,
                    recipeIssueItem=dict(instanceId=tid,name=line['RecipeItemName']),serviceDetails=[detail],
                    preventOverIssue=True,bypassExpirationCheck=False,overrideUOMMismatch=False,catchQtyErrors=False)
    return body,before


async def material(a):
    lid,tid,rid,pid,uid = [identifier(a[k]) for k in ('recipe_list_id','task_id','material_id','product_id','uom_id')]
    row = await one("SELECT TOP 2 t.RecipeItemId,t.RecipeItemName,t.RecipeListId,t.CDOTypeId AS ItemType,"
        "t.ChangeCount AS ItemVersion,t.IsFrozen AS ItemFrozen,t.TaskUsage,t.TaskType,t.ESigRequirementId,"
        "t.TrainingReqGroupId,t.DocumentSetId,t.ScalesId,t.AllowManualWeighOverride,t.UseMaterialFromBatch,"
        "t.AdvanceToNextTask,t.MaxIterations,t.RecipeMaterialListItemId AS LineId,m.RecipeMaterialListItemId,"
        "m.RecipeMaterialListItemName,m.RecipeIssueItemId,m.ProductId,m.UOMId,m.UOM2Id,m.IsFrozen,m.IsEnabled,"
        "m.ChangeCount,m.QtyRequiredNominal,m.IssueControl,m.AllowSubstitution,m.IsPhantom,m.FEFOEnforce,"
        "m.AllowOverConsumption,m.AllowUnderConsumption,m.EffectiveFromDateGMT,m.EffectiveThruDateGMT,"
        "m.AdjustmentValue,m.ScrapPercent,m.SetupQty,m.ReferenceDesignator,m.VendorControl,"
        "p.ProductRevision AS ProductRev,p.ChangeCount AS ProductVersion,p.Status,p.IsFrozen AS ProductFrozen,"
        "u.ChangeCount AS UnitVersion,u.IsFrozen AS UnitFrozen FROM RecipeItem t "
        "JOIN RecipeMaterialListItem m ON m.RecipeIssueItemId=t.RecipeItemId "
        "JOIN Product p ON p.ProductId=m.ProductId JOIN UOM u ON u.UOMId=m.UOMId "
        f"WHERE t.RecipeListId='{lid}'")
    flags(row,'IsFrozen','ItemFrozen','AllowManualWeighOverride','UseMaterialFromBatch','AdvanceToNextTask',
          'AllowSubstitution','IsPhantom','FEFOEnforce','AllowOverConsumption','AllowUnderConsumption',
          'ProductFrozen','UnitFrozen','VendorControl')
    if (row['RecipeItemId']!=tid or row['RecipeIssueItemId']!=tid or row['RecipeListId']!=lid
            or row['RecipeMaterialListItemId']!=rid or row['LineId']!=rid or row['ProductId']!=pid
            or row['UOMId']!=uid or not row['ProductRev'] or num(row['Status'])!=1
            or num(row['TaskUsage'])!=1 or num(row['TaskType'])!=3 or num(row['MaxIterations'])!=1
            or not p.sql_boolean(row['IsEnabled'],'物料启用') or num(row['IssueControl'])!=5
            or num(row['QtyRequiredNominal'])!=a['quantity']
            or any(row[k] for k in ('ESigRequirementId','TrainingReqGroupId','DocumentSetId','ScalesId',
                'UOM2Id','EffectiveFromDateGMT','EffectiveThruDateGMT','ReferenceDesignator'))
            or any(num(row[k]) for k in ('AdjustmentValue','ScrapPercent','SetupQty'))):
        raise ValueError('仅支持原配方直接物料、无追踪、无替代、单单位、首次全量发料。')
    if (await p.query_rows(f"SELECT TOP 1 RecipeItemId FROM RecipeItem WHERE RecipeListId='{lid}' AND RecipeItemId<>'{tid}'")
            or await p.query_rows(f"SELECT TOP 1 RecipeItemId FROM RecipeItemPrerequisiteTasks WHERE RecipeItemId='{tid}'")
            or await p.query_rows(f"SELECT TOP 1 TaskItemId FROM TaskItem WHERE TaskListId='{lid}'")
            or await p.query_rows("SELECT TOP 1 h.TxnId FROM ComponentIssueHistory h JOIN HistoryMainline m "
                "ON m.HistoryMainlineId=h.HistoryMainlineId WHERE m.ContainerId="
                f"'{identifier(a['container_instance_id'])}' AND h.RecipeIssueItemId='{tid}'")):
        raise ValueError('存在前置任务、混合清单或原称配历史。')
    return row


async def snapshot(a):
    service = SERVICES[a['action']]
    if a['service']!=service or not a['comments'].strip():
        raise ValueError('配方动作不符或缺少执行说明。')
    body,before = await recipe(a)
    schema,schemas = await native_contract(service)
    if (set(schema['required'])-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('配方契约不匹配。')
    fields = [k[0].upper()+k[1:] for k in body]+['ProcessESignatures','ESigRequirement','AdditionalESigReqs',
        'ESigDetails','DataCollectionDef','EmailGroup']
    if a['action']=='instruction':
        fields += ['TaskType','IssueActualDetails']
    params = {'execute':'false','$select':','.join(fields)}
    if a['action']=='dispense':
        params['$expand']='ServiceDetails($expand=Actuals)'
    d = await native(service,body,params)
    if (not wire_matches(body,d) or not p.sql_boolean(d['ProcessESignatures'],'签名')
            or any(d[k] not in (None,[]) for k in ('ESigRequirement','AdditionalESigReqs','ESigDetails','DataCollectionDef','EmailGroup'))
            or a['action']=='instruction' and (num(d['TaskType'])!=3 or d['IssueActualDetails'] not in (None,[]))):
        raise ValueError('原生配方预检不符或存在附加动作。')
    if await recipe(a)!=(body,before):
        raise ValueError('配方、批次、任务或物料变化。')
    if a['action']=='dispense':
        item = d['RecipeIssueItem']
        kind = item.get('CDOTypeName') or item.get('CdoTypeName')
        # RecipeIssueItem (7928) is abstract in the standard Designer model.
        if (num(before['material']['ItemType'])<=0 or num(before['material']['ItemType'])==7928
                or not isinstance(kind,str) or kind.strip().lower() in ('','recipeissueitem','recipeitem')):
            raise ValueError('原生预检未解析具体称配任务类型。')
        before['resolved_item_type'] = kind
    return dict(action=a['action'],service=service,container_id=a['container_instance_id'],body=body,before=before,
                impact=before,created_names=[],receipt_marker=a['_receipt_marker'],
                environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))


@mcp.tool
async def prepare_recipe_execution(action:Literal['instruction','dispense'],batch_name:str,batch_id:str,
        container_name:str,container_instance_id:str,master_recipe_id:str,recipe_list_id:str,task_id:str,
        spec_id:str,comments:str,passed:StrictBool|None=None,material_id:str|None=None,
        product_id:str|None=None,uom_id:str|None=None,quantity:StrictInt|None=None)->str:
    """准备加工中批次的单项配方指令或首次无追踪全量发料。instruction 的容器就是批次，须明确 passed。
    dispense 传实际目标容器、配方物料行、产品、单位 ID 及正整数 quantity，不代替秤读数。
    核对计划后 execute_production_station_transition 单次提交，再 verify_production_transaction。"""
    return await prepare(dict(service=SERVICES.get(action),**locals()))


async def receipt(snap,h):
    mid,txn = identifier(h['HistoryMainlineId']),identifier(h['TxnId'])
    b = snap['before']
    body = snap['body']
    row = b['target']
    cid = identifier(row['ContainerId'])
    if h['WorkflowStepId']!=row['WorkflowStepId'] or num(h['StepPass'])!=num(row['CurrentStepPass']):
        raise ValueError('配方历史步骤不符。')
    if snap['action']=='instruction':
        task = await one("SELECT TOP 2 ExecuteTaskHistoryId,HistoryMainlineId,TxnId,CDOTypeId,TaskId,TaskListId,"
            "ElectronicProcedureId,SpecId,Pass,TaskType,CompleteTaskForBatch,MaterialContainerId "
            f"FROM ExecuteTaskHistory WHERE HistoryMainlineId='{mid}'")
        identifier(task['ExecuteTaskHistoryId'])
        if (task['HistoryMainlineId']!=mid or task['TxnId']!=txn or num(task['CDOTypeId'])!=7958
                or task['TaskId']!=body['task']['instanceId'] or task['TaskListId']!=body['taskList']['instanceId']
                or task['ElectronicProcedureId']!=body['electronicProcedure']['instanceId']
                or task['SpecId']!=body['spec']['instanceId'] or num(task['TaskType'])!=3
                or p.sql_boolean(task['Pass'],'结果')!=body['pass'] or task['MaterialContainerId']
                or p.sql_boolean(task['CompleteTaskForBatch'],'联动')):
            raise ValueError('配方任务历史不符。')
        return dict(task=task)
    issue = await one("SELECT TOP 2 ComponentIssueHistoryId,HistoryMainlineId,TxnId,CDOTypeId,BatchId,"
        "MasterRecipeId,RecipeListId,RecipeIssueItemId,BypassExpirationCheck FROM ComponentIssueHistory "
        f"WHERE HistoryMainlineId='{mid}'")
    key = identifier(issue['ComponentIssueHistoryId'])
    flags(issue,'BypassExpirationCheck')
    if (issue['HistoryMainlineId']!=mid or issue['TxnId']!=txn or num(issue['CDOTypeId'])!=7950
            or any(issue[col]!=body[field]['instanceId'] for col,field in [('BatchId','batch'),
              ('MasterRecipeId','masterRecipe'),('RecipeListId','recipeList'),('RecipeIssueItemId','recipeIssueItem')])):
        raise ValueError('称配历史不属于原批次或配方。')
    detail = await one("SELECT TOP 2 IssueHistoryDetailId,ComponentIssueHistoryId,TxnId,ProductId,UOMId,"
        "IssueControl,ActualQtyIssued,ActualQty2Issued,QtyRequired FROM IssueHistoryDetail "
        f"WHERE ComponentIssueHistoryId='{key}'")
    did = identifier(detail['IssueHistoryDetailId'])
    actual = await one("SELECT TOP 2 IssueActualsHistoryId,IssueHistoryDetailId,TxnId,ProductId,ToContainerId,"
        "Qty,Qty2,ManualOverride,IsAutoWeightEntry,FromContainerId,FromLot,SubstitutionReasonId "
        f"FROM IssueActualsHistory WHERE IssueHistoryDetailId='{did}'")
    identifier(actual['IssueActualsHistoryId'])
    flags(actual,'ManualOverride','IsAutoWeightEntry')
    expected = body['serviceDetails'][0]
    if (detail['ComponentIssueHistoryId']!=key or actual['IssueHistoryDetailId']!=did
            or actual['ToContainerId']!=cid or detail['UOMId']!=expected['uom']['instanceId']
            or any(r['TxnId']!=txn or r['ProductId']!=expected['product']['instanceId'] for r in (actual,detail))
            or num(detail['IssueControl'])!=5 or any(actual[k] for k in ('FromContainerId','FromLot','SubstitutionReasonId'))
            or any(num(v)!=expected['qtyRequired'] for v in (actual['Qty'],detail['QtyRequired'],detail['ActualQtyIssued']))
            or any(v is not None and num(v)!=0 for v in (actual['Qty2'],detail['ActualQty2Issued']))):
        raise ValueError('称配物料、数量、单位或实际发料去向不符。')
    return dict(issue=issue,detail=detail,actual=actual)
