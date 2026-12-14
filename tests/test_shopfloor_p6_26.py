import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_18 import run, plan_ids, station, verify, p
from tests.test_shopfloor_p6_19 import (flow,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OWNER,TASK,result,execute,plans,x,echo)
from tools import recipe_execution as rx, activity_points as dp

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-26-contract.json').read_bytes())
B,C,M,L,T,S,R,P,U,H,X,COL,G,D = [f'{i:016x}' for i in range(1,15)]


async def schema(service):
    return DOC[service][service],DOC[service]


@pytest.fixture
def batch(tmp_path,monkeypatch):
    s = dict(reply={},writes=[],target={},line={},history={})
    monkeypatch.setattr(p,'PLAN_DB',tmp_path/'plans.db')
    monkeypatch.setattr(rx,'native_contract',schema)
    for mod,name in [(rx,'material'),(p,'collection'),(p,'quality')]:
        monkeypatch.setattr(mod,'ensure_no_unresolved_'+name,lambda k:None)

    async def native(service,body,params):
        assert params['execute']=='false'
        preview=echo(body)
        if service=='RecipeDispense':
            preview['RecipeIssueItem']['CDOTypeName']='TestDispenseItem'
        return dict(preview,TaskType=3,IssueActualDetails=[],ESigRequirement=None,AdditionalESigReqs=[],
                    ESigDetails=[],ProcessESignatures=True,EmailGroup=None,DataCollectionDef=None)|s['reply']

    async def submit(method,path,**kw):
        s['writes'].append(kw['body'])
        return '{}'

    async def sql(q,*args):
        if 'FROM Container c JOIN CurrentStatus' in q:
            cid = C if C in q else B
            return [dict(ContainerId=cid,ContainerName=cid,BatchId=B,BatchStatus=2,MasterRecipeId=M,
                Status=1,CurrentHoldCount=0,CurrentStatusId=X,ProductId=P,UOMId=U,ProductionComplete=False,
                SpecId=S,WorkflowStepId=L,CurrentStepPass=1,InProcess=True,InRework=False,
                InitialRecipeListId=L,LastCompletedTaskId=None,ChangeCount=1)|s['target']]
        if 'FROM MasterRecipeDetail d' in q:
            return [dict(MasterRecipeId=M,RecipeListId=L,SpecId=S,MasterRev='1',ListRev='1',SpecRev='1',
                MasterFrozen=False,ListFrozen=False,SpecFrozen=False,IsFrozen=False,MasterStatus=1,
                ListStatus=1,SpecStatus=1,PrinterLabelDefinitionId=None,PrerequisiteTaskListId=None,
                ScalesId=None,TargetContainerProductId=P,TargetContainerUOMId=U)]
        base = dict(ESigRequirementId=None,TrainingReqGroupId=None,DocumentSetId=None,TaskType=3,
                    IsFrozen=False,AdvanceToNextTask=False,MaxIterations=1)
        if 'FROM TaskItem WHERE TaskListId=' in q and 'CDOTypeId' in q:
            return [dict(base,TaskItemId=T,TaskItemName='Check',TaskListId=L,CDOTypeId=7262,TaskUsage=2,
                DataCollectionDefId=None,DataCollectionDefBaseId=None,ComputationId=None,TransactionPageId=None)]
        if 'FROM RecipeItem t ' in q:
            return [dict(base,RecipeItemId=T,RecipeItemName='Mix',RecipeListId=L,ItemType=90001,TaskUsage=1,
                ItemFrozen=False,ScalesId=None,AllowManualWeighOverride=False,UseMaterialFromBatch=False,
                LineId=R,RecipeMaterialListItemId=R,RecipeMaterialListItemName='A',RecipeIssueItemId=T,
                ProductId=P,UOMId=U,UOM2Id=None,IsEnabled=True,QtyRequiredNominal=5,IssueControl=5,
                AllowSubstitution=False,IsPhantom=False,FEFOEnforce=False,AllowOverConsumption=False,
                AllowUnderConsumption=False,EffectiveFromDateGMT=None,EffectiveThruDateGMT=None,
                AdjustmentValue=0,ScrapPercent=0,SetupQty=0,ReferenceDesignator=None,VendorControl=False,
                ProductRev='1',Status=1,ProductFrozen=False,UnitFrozen=False)|s['line']]
        if not s['writes']:
            return []
        body=s['writes'][0]
        cid=body['container']['instanceId']
        service=rx.SERVICES['instruction' if cid==B else 'dispense']
        h=dict(HistoryMainlineId=H,TxnId=X)
        if 'FROM HistoryMainline WHERE' in q:
            return [dict(h,HistoryId=H,ContainerId=cid,ContainerName=cid,TxnTypeName=service,
                TxnServiceName=service,TxnParentTypeName=None,WorkflowStepId=L,StepPass=1,
                ReversalStatus=1,Comments=body['comments'])]
        if 'FROM ExecuteTaskHistory' in q:
            return [dict(h,ExecuteTaskHistoryId=X,CDOTypeId=7958,TaskId=T,TaskListId=L,ElectronicProcedureId=M,
                SpecId=S,Pass=False,TaskType=3,CompleteTaskForBatch=False,MaterialContainerId=None)|s['history']]
        if 'FROM ComponentIssueHistory WHERE' in q:
            return [dict(h,ComponentIssueHistoryId=X,CDOTypeId=7950,BatchId=B,MasterRecipeId=M,
                RecipeListId=L,RecipeIssueItemId=T,BypassExpirationCheck=False)]
        if 'FROM IssueHistoryDetail' in q:
            return [dict(IssueHistoryDetailId=D,ComponentIssueHistoryId=X,TxnId=X,ProductId=P,UOMId=U,
                IssueControl=5,ActualQtyIssued=5,ActualQty2Issued=None,QtyRequired=5)]
        if 'FROM IssueActualsHistory' in q:
            return [dict(IssueActualsHistoryId=G,IssueHistoryDetailId=D,TxnId=X,ProductId=P,ToContainerId=C,
                Qty=5,Qty2=None,ManualOverride=False,IsAutoWeightEntry=False,FromContainerId=None,
                FromLot=None,SubstitutionReasonId=None)|s['history']]
        return []
    monkeypatch.setattr(rx,'native',native)
    monkeypatch.setattr(p,'query_rows',sql)
    monkeypatch.setattr(p,'request',submit)
    return s


def recipe(cid,**kw):
    opts=dict(passed=False) if cid==B else dict(material_id=R,product_id=P,uom_id=U,quantity=5)
    return run(rx.prepare_recipe_execution('instruction' if cid==B else 'dispense',B,B,cid,cid,M,L,T,S,
                                           'Checked',**(opts|kw)))


@pytest.mark.parametrize('cid',[B,C])
def test_cycle(batch,cid):
    ids=plan_ids(recipe(cid))
    run(station.execute_production_station_transition(*ids))
    report=run(verify.verify_production_transaction(*ids))
    assert report['transaction_verified'],report
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert len(batch['writes'])==1


@pytest.mark.parametrize('cid,change',[(B,dict(Pass=True)),(C,dict(Qty=4)),(C,dict(ToContainerId=B))])
def test_wrong_receipt(batch,cid,change):
    batch['history']=change
    ids=plan_ids(recipe(cid))
    run(station.execute_production_station_transition(*ids))
    assert not run(verify.verify_production_transaction(*ids))['transaction_verified']


def test_guards(batch):
    assert 'error' in recipe(B,passed=None)
    assert 'error' in recipe(C,quantity=4)
    batch['line']=dict(ItemType=7928)
    assert 'error' in recipe(C)
    batch['line']={}
    batch['target']=dict(BatchId=X)
    assert 'error' in recipe(C)
    batch['target']={}
    batch['reply']=dict(ESigRequirement={'Name':'required'})
    assert 'error' in recipe(B)
    batch['reply']={}
    ids=plan_ids(recipe(C))
    batch['target']=dict(ChangeCount=2)
    run(station.execute_production_station_transition(*ids))
    assert not batch['writes']


@pytest.fixture
def points(flow,monkeypatch):
    s=flow
    s.update(stage=45,changes=dict(DataPointCollectionId=COL),reply={},collection={},point={},samples=[])
    old=x.q.sql_rows

    async def sql(query,limit):
        if 'FROM DataPointCollection WHERE' in query:
            return [dict(DataPointCollectionId=COL,DataPointCollectionName='Sheet',ParentId=TASK,
                CDOTypeId=8131,IsFrozen=False,ChangeCount=1)|s['collection']]
        if 'FROM DataPointCollectionGroup WHERE' in query:
            return [dict(DataPointCollectionGroupId=G,DataPointCollectionGroupName='G',DataPointCollectionId=COL,
                CDOTypeId=8125,IsFrozen=False,ChangeCount=1,LastEnteredById=None,LastEnteredOnGMT=None,MinimumSamples=1)]
        if 'FROM DataPoint WHERE' in query:
            return [dict(DataPointId=D,DataPointName='P',DataCollectionDefId=G,CDOTypeId=8128,
                DataType=1,IsFrozen=False,ChangeCount=1,MinimumSamples=1)|s['point']]
        if 'FROM CollectDataPointsHistory' in query:
            return []
        if 'FROM DPCollectionPointSample' in query:
            return s['samples']
        return await old(query,limit)

    async def load(method,path,**kw):
        assert path.endswith('/CollectDataPoints/PerformEvent')
        assert kw['body']['event']==dict(eventName='Load')
        return json.dumps(dict(echo(kw['body']['inputData']),Employee={'InstanceId':OWNER},
            User={'InstanceId':OWNER},ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[],
            ESigDetails=[],EmailGroup=None,Submit=False,ServiceDetails=[
                dict(Group=dict(Name='G',InstanceId=G),MinimumSamples=1,ServiceDetails=[
                    dict(Point=dict(Name='P',InstanceId=D),MinimumSamples=1,DataType=1,Samples=[])])])|s['reply'])

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(dp,'request',load)
    monkeypatch.setattr(x,'native_contract',schema)
    return s


def collect(values):
    return result(x.prepare_quality_process_object('collect_points','E',EVENT,'Org',TASK,'Activity',45,
                  'Measured',collection_id=COL,point_values=values))


def test_collect(points):
    ready=collect({D:[5]})
    assert 'error' not in ready,ready
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    check=result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert check['history_candidates']==[] and not check['retry_allowed'] and not check['verified_success']
    [(service,body)]=points['posts']
    assert service=='CollectDataPoints' and body['submit'] is True
    assert body['serviceDetails'][0]['serviceDetails'][0]['samples']==[dict(cellName='1',dataValue='5')]


@pytest.mark.parametrize('patch',[dict(collection=dict(ParentId=X)),dict(point=dict(IsFrozen=True)),
    dict(samples=[dict(DPCollectionPointSampleId=X)]),dict(reply=dict(User=dict(InstanceId=X))),
    dict(reply=dict(Submit=True))])
def test_collect_guard(points,patch):
    points.update(patch)
    assert 'error' in collect({D:[5]})
    assert not points['posts']


@pytest.mark.parametrize('values',[{D:[]},{X:[5]},{D:[5]*21},{D:[True]}])
def test_samples(points,values):
    assert 'error' in collect(values)
    assert not points['posts']
