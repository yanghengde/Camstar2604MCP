import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import factory_modeling, process_context

CAL = {'Name': 'C', 'InstanceID': '1' * 16}
SHIFT = {'Name': 'N', 'InstanceID': '2' * 16}
START = '2026-12-13T00:00:00+08:00'
END = '2026-12-14T00:00:00+08:00'


def assignment(i, a, b):
    return {'InstanceID': f'{i:016x}', 'Shift': SHIFT, 'ShiftStart': a, 'ShiftEnd': b,
            'CalendarDate': '2026-12-14T00:00:00+08:00'}


def call(**kw):
    args = dict(entity='MfgCalendars', instance_id=CAL['InstanceID'], view='shift_window',
                shift_start=START, shift_end=END)
    return json.loads(asyncio.run(factory_modeling.get_factory_modeling_object(**{**args, **kw})))


@pytest.fixture
def responses(monkeypatch):
    calendar = {**CAL, 'MfgCalendarShifts': []}
    factory = {'Name': 'F', 'InstanceID': '3' * 16, 'MfgCalendar': CAL}
    pages = [CAL, calendar, {'value': [SHIFT]}, {'value': [factory]}, calendar]
    http = AsyncMock(side_effect=lambda *args, **kw: json.dumps(pages.pop(0)))
    monkeypatch.setattr(process_context, 'request', http)
    return pages, http


def test_window_boundaries_and_manufacturing_date(responses):
    pages, http = responses
    pages[1]['MfgCalendarShifts'] = [
        assignment(1, '2026-12-12T20:00+08:00', START),
        assignment(2, '2026-12-12T15:00Z', '2026-12-13T01:00+08:00'),
        assignment(3, START, '2026-12-13T08:00+08:00'),
        assignment(4, '2026-12-13T08:00+08:00', '2026-12-13T16:00+08:00'),
        assignment(5, '2026-12-13T23:00+08:00', '2026-12-14T07:00+08:00'),
        assignment(6, END, '2026-12-14T08:00+08:00')]
    result = call()
    assert result['complete'] and result['outside_window_count'] == 2
    assert len(result['selected']) == 3 and len(result['carry_in']) == 1
    assert result['carry_in'][0]['cross_date']
    last = result['selected'][-1]
    assert last['extends_past_end'] and last['manufacturing_date'] == END
    assert result['overlap_count'] == 1
    assert result['overlap_pairs'] == [[result['carry_in'][0]['id'], result['selected'][0]['id']]]
    assert result['factories'][0]['name'] == 'F'
    assert all(c.args[0] == 'GET' for c in http.await_args_list)
    assert http.await_args_list[-1].kwargs['params'] == {'$expand': 'MfgCalendarShifts'}


def test_empty_calendar(responses):
    result = call()
    assert result['complete'] and result['selected'] == result['carry_in'] == []
    assert result['protection_unknown'] == ['locked', 'frozen']


@pytest.mark.parametrize('args', [
    dict(shift_start='2026-12-12T23:00'), dict(shift_end=START), dict(shift_start=END),
    dict(shift_end='2026-12-14T00:00Z'), dict(entity='Shifts'), dict(view='details'),
    dict(shift_end='bad'), dict(shift_start='')])
def test_invalid_window_rejected_before_get(responses, args):
    assert 'error' in call(**args)
    responses[1].assert_not_awaited()


@pytest.mark.parametrize('case,stage', [
    ('missing', 'calendar'), ('next', 'calendar'), ('duplicate', 'calendar'),
    ('timezone', 'assignments'), ('duration', 'assignments'), ('unresolved', 'assignments'),
    ('limit', 'shifts'), ('mismatch', 'factories'), ('drift', 'stability')])
def test_unknown_is_not_an_empty_window(responses, case, stage):
    pages, _ = responses
    row = assignment(1, START, END)
    pages[1]['MfgCalendarShifts'] = [row]
    if case == 'missing':
        del pages[1]['MfgCalendarShifts']
    elif case == 'next':
        pages[1]['MfgCalendarShifts@odata.nextLink'] = 'more'
    elif case == 'duplicate':
        pages[1]['MfgCalendarShifts'].append(row)
    elif case == 'timezone':
        row['ShiftEnd'] = '2026-12-14T00:00'
    elif case == 'duration':
        row['ShiftEnd'] = START
    elif case == 'unresolved':
        pages[2]['value'] = []
    elif case == 'limit':
        pages[2]['value'] = [dict(Name='S', InstanceID=f'{i:016x}') for i in range(1, 202)]
    elif case == 'mismatch':
        pages[3]['value'][0]['MfgCalendar'] = {**CAL, 'Name': 'X'}
    elif case == 'drift':
        pages[-1] = {**CAL, 'MfgCalendarShifts': []}
    result = call()
    assert not result['complete'] and result['unknown'] == [stage]

def test_site_offset_only_for_naive_assignment_times(responses, monkeypatch):
    monkeypatch.setenv("CAMSTAR_CALENDAR_UTC_OFFSET", "+08:00")
    responses[0][1]["MfgCalendarShifts"] = [
        assignment(1, "2026-12-13T20:00:00", "2026-12-14T08:00:00")]
    result = call()
    assert result["complete"] and result["selected"][0]["cross_date"]
    assert result["selected"][0]["start"] == "2026-12-13T20:00:00+08:00"
    assert "error" in call(shift_start="2026-12-13T00:00:00")

def test_null_calendar_projection_is_confirmed_by_detail(responses):
    pages, http = responses
    factory = pages[3]["value"][0]
    pages.insert(4, dict(factory))
    factory["MfgCalendar"] = None
    result = call()
    assert result["complete"] and result["factories"] == [{"name":"F", "id":"3"*16}]
    assert http.await_count == 6
