"""Read-only manufacturing calendar inspection. No maintenance events."""
from datetime import datetime
import os
import re

from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext

LIMIT = 200
ERRORS = (ValueError, TypeError, AttributeError, KeyError, OverflowError, OSError)


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6}0?)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', value):
        raise ValueError('时间须使用 ISO 8601 并明确 UTC 偏移，例如 2026-12-13T08:00:00+08:00。')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def identity(row):
    key = row.get('InstanceID') or row.get('InstanceId')
    if not isinstance(key, str) or not re.fullmatch('[a-fA-F0-9]{16}', key) or key == '0' * 16:
        raise ValueError('缺少有效 ID。')
    return key.lower()


def named(row):
    name = row['Name']
    if not isinstance(name, str) or not name.strip():
        raise ValueError('对象名称无效。')
    return {'id': identity(row), 'name': name}


def bounded(data, field):
    rows = data[field]
    if not isinstance(rows, list) or _has_next_link(data) or len(rows) > LIMIT:
        raise ValueError('列表不完整。')
    if len({identity(r) for r in rows}) != len(rows):
        raise ValueError('列表 ID 重复。')
    return rows


async def directory(ctx, entity):
    fields = 'InstanceID,Name' + (',MfgCalendar' if entity == 'Factories' else '')
    page = await ctx.get(entity, params={'$select': fields, '$top': LIMIT + 1})
    return bounded(page, 'value')


def assignment_timestamp(value):
    """Only source timestamps may use the configured site offset."""
    if isinstance(value, str) and re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6}0?)?)?', value):
        offset = os.getenv("CAMSTAR_CALENDAR_UTC_OFFSET", "").strip()
        if re.fullmatch(r"[+-](?:0\d|1[0-3]):[0-5]\d|[+-]14:00", offset):
            return timestamp(value + offset)
    return timestamp(value)


def analyze(rows, shifts, start, end):
    by_id = {identity(s): named(s) for s in shifts}
    intervals = []
    for row in rows:
        a, b = (assignment_timestamp(row[k]).astimezone(start.tzinfo) for k in ('ShiftStart', 'ShiftEnd'))
        if b <= a:
            raise ValueError('排班起止无效。')
        if a >= end or b <= start:
            continue
        ref = row['Shift']
        shift = by_id[identity(ref)]
        if ref.get('Name') is not None and ref['Name'] != shift['name']:
            raise ValueError('班次身份不符。')
        item = {'id': identity(row), 'shift': shift, 'start': a.isoformat(), 'end': b.isoformat(),
                'manufacturing_date': row.get('CalendarDate'), 'team': row.get('Team'),
                'cross_date': a.date() != b.date(), 'extends_past_end': b > end,
                'frozen': row.get('IsFrozen')}
        intervals.append((a, b, item))
    intervals.sort(key=lambda x: x[0])
    selected, carry_in, overlaps = [], [], []
    pair_count = 0
    for i, (a, b, item) in enumerate(intervals):
        (selected if a >= start else carry_in).append(item)
        for other_start, _, other in intervals[i + 1:]:
            if other_start >= b:
                break
            pair_count += 1
            if pair_count <= 50:
                overlaps.append([item['id'], other['id']])
    return {'selected': selected, 'carry_in': carry_in, 'overlap_count': pair_count,
            'overlap_pairs': overlaps, 'pairs_truncated': pair_count > len(overlaps),
            'outside_window_count': len(rows) - len(intervals)}


async def inspect_window(ref, shift_start, shift_end):
    start, end = timestamp(shift_start), timestamp(shift_end)
    if start.utcoffset() != end.utcoffset() or start >= end:
        raise ValueError('窗口两端须使用相同 UTC 偏移且开始早于结束。')
    ctx = ReadContext(6 + LIMIT)
    out = {'view': 'shift_window', 'complete': False, 'unknown': [],
           'shift_start': start.isoformat(), 'shift_end': end.isoformat(),
           'note': '按开始时间左闭右开，carry_in 仅供核对。时间重叠需结合班组复核。只读，未执行 CheckShiftAction。'}
    stage = 'calendar'
    try:
        obj = await ctx.resolve('MfgCalendars', ref, revisioned=False)
        target = named(obj)

        async def snapshot():
            data = await ctx.get('MfgCalendars', obj['InstanceID'], params={'$expand': 'MfgCalendarShifts'})
            if named(data) != target:
                raise ValueError('日历身份不一致。')
            return {'rows': bounded(data, 'MfgCalendarShifts'), 'locked': data.get('InstanceLocked'),
                    'frozen': data.get('IsFrozen'), 'max_shift_duration': data.get('MaxShiftDuration')}

        before = await snapshot()
        out['calendar'] = {**target, **{k: v for k, v in before.items() if k != 'rows'}}
        out['protection_unknown'] = [k for k in ('locked', 'frozen') if type(before[k]) is not bool]
        stage = 'shifts'
        shifts = await directory(ctx, 'Shifts')
        out['shift_master_count'] = len(shifts)
        stage = 'assignments'
        out.update(analyze(before['rows'], shifts, start, end))
        out['assignment_count'] = len(before['rows'])
        stage = 'factories'
        factories = []
        visible = await directory(ctx, 'Factories')
        out['factory_count'] = len(visible)
        for factory in visible:
            link = factory['MfgCalendar']
            if link is None:
                # The collection endpoint can project a null link even for bound factories.
                detail = await ctx.get('Factories', identity(factory))
                if named(detail) != named(factory):
                    raise ValueError('Factory identity changed during calendar lookup')
                link = detail['MfgCalendar']
                if link is None:
                    continue
            matches = identity(link) == target['id']
            if link.get('Name') is not None and (link['Name'] == target['name']) != matches:
                raise ValueError('工厂日历引用不一致。')
            if matches:
                factories.append(named(factory))
        out['factories'] = factories
        stage = 'stability'
        if await snapshot() != before:
            raise ValueError('日历已变化。')
        out['complete'] = True
    except ERRORS:
        out['unknown'].append(stage)
        out['warning'] = '检查未完成。请核对权限、身份、时区、分页或日历并发变化。每个来源最多 200 行。'
    return out
