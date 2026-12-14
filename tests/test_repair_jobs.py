import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from scripts.component_issue_fault_harness import echo
from tools import collection_submission, repair_jobs as jobs, resource_execution as plans, resource_operations as resource


def key(value):
    return f'{value:016x}'


RID, STATUS, ORDER, MODEL, JOB, STAGE, EMPLOYEE, RULE = map(key, range(1, 9))


def run(coroutine):
    return json.loads(asyncio.run(coroutine))


def test_repair_plan_lifecycle_binds_each_action_to_the_same_job_and_technician(monkeypatch, tmp_path):
    monkeypatch.setattr(plans, 'PLAN_DB', tmp_path / 'resource.sqlite')
    monkeypatch.setattr(collection_submission, 'PLAN_DB', tmp_path / 'collection.sqlite')
    device = {'InstanceID': RID, 'Name': 'Press', 'IsFrozen': False}
    space = {'ResourceId': RID, 'ProductionStatusId': STATUS, 'IsFrozen': 'false', 'ChildCount': '0'}
    monkeypatch.setattr(resource, 'read_resource', AsyncMock(return_value=device))
    monkeypatch.setattr(resource, 'operational', AsyncMock(return_value=space))
    objects = {'JobModels': {'Name': 'Basic repair', 'InstanceID': MODEL, 'IsFrozen': False},
               'JobOrders': {'Name': 'MO-001', 'InstanceID': ORDER, 'IsFrozen': False, 'JobModel': {'InstanceId': MODEL}},
               'Employees': {'Name': 'Tech', 'InstanceID': EMPLOYEE, 'IsFrozen': False},
               'NumberingRules': {'Name': 'Repair IDs', 'InstanceID': RULE, 'IsFrozen': False}}
    monkeypatch.setattr(resource.ReadContext, 'resolve', AsyncMock(side_effect=lambda entity, *_a, **_k: objects[entity]))
    monkeypatch.setattr(jobs, 'native_contract', AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(jobs, 'normalize_modeling_payload', lambda _service, body, *_a, **_k: body)
    job = {}
    worker = {}
    header = {}
    history = {}
    tech_history = {}
    omit_tech_receipt = False
    stage = {'StageId': STAGE, 'StageSequence': '1', 'AllowComplete': 'true', 'ChecklistCount': '0',
             'RequireCauseCode': 'false', 'RequireSymptomCode': 'false', 'RequireRepairCode': 'false', 'IsFrozen': 'false'}
    async def sql(query):
        if 'FROM A_JobTxnHistoryDetail' in query:
            records = [] if omit_tech_receipt else [tech_history]
        elif 'FROM A_JobTxnHistory' in query:
            records = [history]
        elif 'FROM A_JobModelDetail d' in query:
            records = [stage]
        elif 'FROM A_JobOrderDetail' in query:
            records = [{'ResourceId': RID}]
        elif 'FROM A_JobTechnician' in query:
            records = [worker] if worker else []
        elif 'FROM A_Job WHERE' in query:
            records = [job] if job else []
        elif 'FROM MaintenanceStatus' in query:
            records = []
        else:
            raise AssertionError(query)
        return copy.deepcopy(records)

    monkeypatch.setattr(resource, 'query_rows', sql)
    monkeypatch.setattr(resource, 'history_headers', AsyncMock(side_effect=lambda *a, **k: [copy.deepcopy(header)]))

    async def preview(method, path, *, body, params, **kwargs):
        assert method == 'POST' and params['execute'] == 'false'
        if path != '/api/JobCreate':
            assert 'JobOrderNumberingRule' not in params['$select']
        return json.dumps({'data': {**echo(body), 'JobStatus': job.get('JobStatus'),
                                    'JobStatusExpected': job.get('JobStatus'), 'ProcessESignatures': 'true'}})

    monkeypatch.setattr(resource, 'request', preview)
    statuses = {'JobCreate': 'Created', 'JobAssign': 'Assigned', 'JobAcknowledge': 'Acknowledged',
                'JobClockOn': 'Clocked on', 'JobClockOff': 'Clocked off', 'JobComplete': 'Complete'}
    writes = []

    async def submit(method, url, *, json, params, **kwargs):
        assert method == 'POST' and params == {'execute': 'true'}
        service = url.rsplit('/', 1)[-1]
        writes.append(service)
        sequence = len(writes)
        native_mid, native_txn = key(100 + sequence), key(200 + sequence)
        before_status = job.get('JobStatus')
        job.update(JobId=JOB, JobOrderId=ORDER, JobOrderName='MO-001', ResourceId=RID, JobModelId=MODEL,
                   StageId=STAGE, StageSequence='1', IsFrozen='false', JobStatus=statuses[service],
                   ChangeCount=str(sequence), CreateDate='2026-12-05T08:01:00', LastIntegrationTxnId=native_mid,
                   AssignCount='0' if service == 'JobCreate' else '1', ActiveClockOnCount='1' if service == 'JobClockOn' else '0')
        if service == 'JobComplete':
            job['CompleteDate'] = '2026-12-05T08:10:00'
        header.update(HistoryMainlineId=native_mid, HistoryId=JOB, TxnId=native_txn, ResourceId=RID,
                      TxnTypeName=service, TxnServiceName=service, Comments=json['comments'], ReversalStatus='1')
        history.update(JobTxnHistoryId=key(300 + sequence), HistoryMainlineId=native_mid, HistoryId=JOB,
                       TxnId=native_txn, IntegrationTxnId=native_mid, JobId=JOB, JobOrderId=ORDER, JobOrderName='MO-001',
                       JobModelId=MODEL, FromJobStatus=before_status, JobStatus=job['JobStatus'])
        if service in ('JobAssign', 'JobAcknowledge', 'JobClockOn', 'JobClockOff'):
            worker.update(JobId=JOB, TechnicianId=EMPLOYEE, TechnicianStatus=job['JobStatus'],
                          AcknowledgeCount='0' if service == 'JobAssign' else '1',
                          ClockOnCount='1' if service in ('JobClockOn', 'JobClockOff') else '0')
            if service == 'JobClockOn':
                worker['ClockOnDate'] = '2026-12-05T08:03:00'
            if service == 'JobClockOff':
                worker['LastClockOffDate'] = '2026-12-05T08:09:00'
            tech_history.update(JobTxnHistoryDetailId=key(400 + sequence), JobTxnHistoryId=history['JobTxnHistoryId'],
                                TxnId=native_txn, **worker)
        return SimpleNamespace(status_code=200, text='{}', json=lambda: {})

    monkeypatch.setattr(plans, 'get_client', lambda: SimpleNamespace(request=submit))
    lifecycle = ('create', 'assign', 'acknowledge', 'clock_on', 'clock_off', 'complete')
    for action in lifecycle:
        if action == 'create':
            options = {'job_model_name': 'Basic repair', 'numbering_rule_name': 'Repair IDs'}
        else:
            options = {'job_order_name': 'MO-001'}
            if action != 'complete':
                options['technician_name'] = 'Tech'
        ready = run(resource.prepare_resource_repair(action, 'Press', **options))
        assert ready['state'] == 'ready', ready
        ids = ready['plan_id'], ready['plan_digest']
        assert run(plans.execute_resource_change(*ids))['state'] == 'unknown'
        assert run(plans.execute_resource_change(*ids))['submitted'] is False
        if action == 'assign':
            omit_tech_receipt = True
            assert not run(plans.reconcile_resource_change(*ids))['verified_success']
            assert run(resource.prepare_resource_repair('acknowledge', 'Press', **options))['submitted'] is False
            omit_tech_receipt = False
        verified = run(plans.reconcile_resource_change(*ids))
        assert verified['verified_success'], verified
        assert verified['job_order']['instance_id'] == ORDER
    assert writes == [jobs.SERVICES[action] for action in lifecycle]


def test_maintenance_completion_requires_single_assignment_and_native_history(monkeypatch, tmp_path):
    monkeypatch.setattr(plans, 'PLAN_DB', tmp_path / 'resource.sqlite')
    monkeypatch.setattr(collection_submission, 'PLAN_DB', tmp_path / 'collection.sqlite')
    device = {'InstanceID': RID, 'Name': 'Press', 'IsFrozen': False}
    monkeypatch.setattr(resource, 'read_resource', AsyncMock(return_value=device))
    monkeypatch.setattr(resource, 'operational', AsyncMock(return_value={
        'ResourceId': RID, 'IsFrozen': 'false', 'ProductionStatusId': STATUS, 'ChildCount': '0'}))
    req = {'Name': 'Monthly', 'InstanceID': MODEL, 'Revision': 'A', 'Status': 1,
           'DataCollectionDef': None, 'ESigRequirement': None, 'DocumentSet': None}
    monkeypatch.setattr(resource.ReadContext, 'resolve', AsyncMock(return_value=req))
    monkeypatch.setattr(resource.ReadContext, 'get', AsyncMock(return_value={**req, 'Checklist': []}))
    from tools import component_corrections
    monkeypatch.setattr(component_corrections, 'native_contract', AsyncMock(return_value=({}, {})))
    import core.modeling_payload
    monkeypatch.setattr(core.modeling_payload, 'normalize_modeling_payload', lambda _service, body, *_a, **_k: body)
    current = {'MaintenanceReqId': MODEL, 'ActivationDateGMT': '2026-11-05T06:00:00',
               'ResourceId': RID, 'MaintenanceStatusId': STATUS, 'ChangeCount': '1', 'JobId': JOB}
    header = {'HistoryMainlineId': key(11), 'HistoryId': RID, 'TxnId': key(12), 'ResourceId': RID,
              'TxnTypeName': 'CompleteMaintenance', 'TxnServiceName': 'CompleteMaintenance', 'ReversalStatus': '1'}
    summary = {'CompleteMaintenanceHistoryId': key(13), 'HistoryMainlineId': key(11), 'HistoryId': RID,
               'TxnId': key(12), 'ForceMaintenance': 'false', 'ResetAll': 'true'}

    async def query(sql):
        if 'FROM AssignedMaintReq' in sql:
            assert 's.JobId' in sql
            return [copy.deepcopy(current)]
        assert 'FROM CompleteMaintenanceHistory' in sql
        return [summary]

    async def preview(method, path, *, body, params, **kwargs):
        assert (method, path, params['execute']) == ('POST', '/api/CompleteMaintenance', 'false')
        assert body['forceMaintenance'] is False and body['resetAll'] is False
        return json.dumps({'data': {**echo(body), 'ProcessESignatures': True}})

    monkeypatch.setattr(resource, 'query_rows', query)
    monkeypatch.setattr(resource, 'request', preview)
    monkeypatch.setattr(resource, 'history_headers', AsyncMock(return_value=[header]))
    client = AsyncMock(return_value=SimpleNamespace(status_code=200, text='{}', json=lambda: {}))
    monkeypatch.setattr(plans, 'get_client', lambda: SimpleNamespace(request=client))
    assert '关联维修任务' in run(resource.prepare_resource_maintenance_completion('Press', 'Monthly', 'A'))['error']
    current['JobId'] = ''
    ready = run(resource.prepare_resource_maintenance_completion('Press', 'Monthly', 'A'))
    assert ready['state'] == 'ready', ready
    ids = ready['plan_id'], ready['plan_digest']
    assert run(plans.execute_resource_change(*ids))['state'] == 'unknown'
    assert client.call_args.kwargs['params'] == {'execute': 'true'}
    header['Comments'] = ready['request_preview']['body']['comments']
    current.update(MaintCompletionDateGMT='2026-12-05T06:00:00', LastRevTxnId=key(12))
    assert not run(plans.reconcile_resource_change(*ids))['verified_success']
    summary['ResetAll'] = 'false'
    assert run(plans.reconcile_resource_change(*ids))['verified_success']
