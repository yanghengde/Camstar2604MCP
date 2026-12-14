"""Fixed DELETE base paths and exact storage bindings. No automatic subtype selection."""
from typing import Literal

from tools import catalog_delete_dependencies as deps

BASES = {
    'Applications': ('ChangeMgtApplications',),
    'Bills': ('ERPBOMs',),
    'DataTransports': ('FTPTransports','MSMQTransports','SMTPTransports','WebServiceTransports'),
    'MaintenanceReqs': ('DateReqs','RecurringDateReqs','ThruputReqs'),
    'NamedDataObjectEntitySubEntities': ('Occupations','PriorityCodes','BillTypes'),
    'ObjectGroups': ('BonusReasonGroups',),
    'ProcessLists': ('TaskLists',),
    'ProcessObjectTemplates': ('PhaseTemplates','PlanTemplates'),
    'RevisionedObjectEntitySubEntities': ('ERPBOMs','TaskLists','DateReqs'),
    'UIProviderComponents': ('WebParts',),
    'UserCodes': ('Occupations','BillTypes','PriorityCodes'),
    'UserCodeWithWMs': ('PriorityCodes',),
}
DIRECT={'ActivityTmpltDisps','isImages'}
ROUTES=BASES.keys() | DIRECT
Entity=Literal[tuple(sorted(ROUTES))]
MAINT={'DateReqs','RecurringDateReqs','ThruputReqs'}
VERSIONED=MAINT | {'TaskLists','ERPBOMs','isImages'}
TABLES={**dict.fromkeys(MAINT,'MaintenanceReq'),'ActivityTmpltDisps':'ActivityTemplate'}
PARENT={'ERPBOMs':'Bill','TaskLists':'ProcessList','WebParts':'UIProviderComponent',
        'ActivityTmpltDisps':'ActivityTemplate'}
NOTES={
    'Applications':'仅 ChangeMgtApplication，检查工厂及提醒关联。',
    'Bills':'仅空 ERPBOM 旧版，禁止外部控制和物料行。',
    'DataTransports':'须能同时读取基类和具体传输实例，拒绝时不改道。',
    'MaintenanceReqs':'仅非当前版，要求双路径身份一致并检查分配、历史和提醒。',
    'NamedDataObjectEntitySubEntities':'仅明确选择的非版本目录，要求双路径身份一致。',
    'ObjectGroups':'仅空 BonusReasonGroup，检查成员、子组、默认设置和工序。',
    'ProcessLists':'仅无任务、无执行引用的 TaskList 旧版。',
    'ProcessObjectTemplates':'仅无清单、文档集、规则和组织引用的模板。',
    'RevisionedObjectEntitySubEntities':'仅明确指定的非当前版本，核实原当前版。',
    'UIProviderComponents':'仅无开发者个性化及已知引用的 WebPart，须另核实文本引用。',
    'UserCodes':'仅明确的代码子类，检查生产和历史引用。',
    'UserCodeWithWMs':'仅无 WIP 消息管理记录的 PriorityCode。',
    'ActivityTmpltDisps':'仅无清单、处置、采集定义、组织、规则及同名活动的模板。',
    'isImages':'仅无附件、标识符、文件版本、上传和 XShare 引用的非当前版。',
}
LINKS={
    'ChangeMgtApplications': ('ContentCollaborationReminder.ParentId','Factory.ChangeMgtApplicationId',
                              'PackageApprovalReminder.ParentId'),
    'ERPBOMs': ('A_ResourceBOMMaterialListItem.PhantomBillId','Container.BOMId','HVIssueHistoryDetail.BOMId',
                'RecipeMaterialListItem.PhantomBillId','BOMMaterialListItem.PhantomBillId',
                'ContainerMaterialListItem.PhantomBillId','MfgOrder.ERPBOMId','MfgOrderMaterialListItem.PhantomBillId',
                'Product.ERPBOMId','Product.ERPBOMBaseId','BOMMaterialListItem.ERPBOMId'),
    **dict.fromkeys(MAINT,('AssignedMaintReq.MaintenanceReqId','CompleteMaintHistoryDetails.MaintenanceReqId',
                           'A_MaintenanceReqChecklist.MaintenanceReqId','MaintReqDueEmailTarget.MaintenanceReqId',
                           'MaintReqPastDueEmailTarget.MaintenanceReqId','MaintReqPendingEmailTarget.MaintenanceReqId')),
    'BillTypes': ('A_ResourceBOM.BillTypeId','BOM.BillTypeId','ERPBOM.BillTypeId'),
    'TaskLists': ('ExecuteTaskHistory.TaskListId','RecipeItem.RecipeListId','TaskItem.TaskListId',
                  'EProcedureDetail.TaskListId','EProcedureDetail.TaskListBaseId','TaskList.PrerequisiteTaskListId',
                  'MasterRecipeDetail.TaskListId','MasterRecipeDetail.TaskListBaseId','MfgOrderExecutedTaskList.TaskListId',
                  'MfgOrderTaskList.PrerequisiteTaskListId','RecipeList.PrerequisiteTaskListId'),
    'WebParts': deps.LINKS['WebParts']+('UITarget.TargetId',),
    **{g:tuple(g[:-1]+suffix+'.'+g[:-1]+'Id' for suffix in ('Organizations','onCompleteRules','onStartRules'))
       for g in ('PhaseTemplates','PlanTemplates')},
    'ActivityTmpltDisps': ('ActivityTemplateonExecuteRules.ActivityTemplateId','ActivityTemplateOrganizations.ActivityTemplateId',
                           'Activity.ActivityName'),
    'isImages': tuple(t+'.isImageId' for t in ('BOMMaterialListItem','ContainerMaterialListItem','MfgOrderMaterialListItem',
                     'MfgOrderTaskList','Product','ProductMaterialListItem','RecipeList','RecipeMaterialListItem','TaskList')),
}
EXTRA={
    'ERPBOMs':'d.ExternallyControlled=0 AND d.ERPRouteId IS NULL AND d.ERPRouteBaseId IS NULL',
    'TaskLists':'d.PrerequisiteTaskListId IS NULL',
    'WebParts':'d.DeveloperPersonalizationId IS NULL',
    'PriorityCodes':'d.WIPMsgDefMgrId IS NULL',
    'ActivityTmpltDisps':'d.ChecklistId IS NULL AND d.DispositionId IS NULL AND d.DataCollectionDefId IS NULL AND d.DocumentSetId IS NULL',
    'isImages':('d.IsAttachment=0 AND d.AttachmentHolderId IS NULL AND d.Identifier IS NULL AND d.FileVersion IS NULL '
                'AND d.XShareURN IS NULL AND d.XShareCollabspaceId IS NULL AND d.XShareContainerId IS NULL '
                'AND d.XShareContainerName IS NULL AND d.XShareParentFolder IS NULL AND d.WIPMsgDefMgrId IS NULL'),
    **dict.fromkeys(('PhaseTemplates','PlanTemplates'),'d.ChecklistId IS NULL AND d.DocumentSetId IS NULL'),
}


def cdo(child):
    return 'ActivityTemplateDisposition' if child=='ActivityTmpltDisps' else child[:-1]


def validate(base,child):
    if base not in BASES or child not in BASES[base]:
        raise ValueError('请按删除契约选择明确的 concrete_entity。')


async def check_detail(net,client,base,child,key,name,rev):
    cols='InstanceID,Name,IsFrozen,InstanceLocked'+(',Revision,IsRevOfRcd' if rev else '')
    if base:
        row=await net.read(client,f'/api/{base}/{key}',{'$select':cols})
        if (row['InstanceID']!=key or row['Name']!=name or row['IsFrozen'] is not False
                or row['InstanceLocked'] is not False or row.get('CDOTypeName',cdo(child))!=cdo(child)
                or (rev and (row['Revision']!=rev or row['IsRevOfRcd'] is not False))):
            raise ValueError
    if child=='BonusReasonGroups':
        fields=('Entries','Groups','ResolvedEntries','DefaultForObjectTypes')
        row=await net.read(client,f'/api/{child}/{key}',{'$select':','.join(('InstanceID','Name',*fields))})
        if row['InstanceID']!=key or row['Name']!=name or any(row[k]!=[] for k in fields):
            raise ValueError
    if child=='isImages':
        from tools.catalog_image_revision import FILE
        row=await net.read(client,f'/api/{child}/{key}',{'$select':','.join(('InstanceID','Name','Revision',*FILE))})
        if ((row['InstanceID'],row['Name'],row['Revision'])!=(key,name,rev)
                or row['IsAttachment'] is not False or row['UploadFile'] is not False
                or any(row[k] not in (None,'') for k in FILE if k not in ('IsAttachment','UploadFile','AuthenticationType'))):
            raise ValueError
