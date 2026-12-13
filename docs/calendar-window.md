# 制造日历班次窗口

查询指定日历时，使用现有 `get_factory_modeling_object`。省略 `view` 仍返回原始详情。下例查询北京时间 2026 年 12 月 13 日开始的班次。

```python
get_factory_modeling_object(
    entity="MfgCalendars", name="示例日历", view="shift_window",
    shift_start="2026-12-13T00:00:00+08:00",
    shift_end="2026-12-14T00:00:00+08:00"
)
```

可改用列表返回的 `instance_id`。窗口两端须带相同的固定 UTC 偏移。跨夏令时切换请拆分窗口，传入各段的实际偏移。返回的班次时间按窗口偏移展示，制造日期保留服务端原值。

## 如何读结果

先检查 `complete` 和 `unknown`。不完整时，已返回的部分数据仅供排查。每个来源最多核实 200 行，包含窗口外排班。缺失集合、分页、重复 ID、无法确认的时间或窗口相关班次引用、复读日历不一致都会使检查不完整。工厂与班次主档各读一次，不能保证多对象事务一致性。

| 字段 | 解释 |
| --- | --- |
| selected | 按 `shift_start <= ShiftStart < shift_end` 选取。结束时间超出窗口的排班仍在其中。 |
| carry_in | 窗口开始前已开班且窗口开始时尚未结束。前晚 23 点至当天 7 点的夜班在此列，恰好凌晨结束的班次排除。 |
| manufacturing_date | 原始 CalendarDate。跨日班次的制造日期由工厂设定，不能从开始日期推导。 |
| overlap_count、overlap_pairs | 在上述两组中检查时间交叠。首尾相接不计重叠。返回全部配对数及前 50 对排班 ID，超出时 pairs_truncated 为真。不同班组可并行，须结合业务复核。 |
| factories | 当前账号可见且通过 MfgCalendar 直接关联的工厂。 |
| protection_unknown | 日历锁定或冻结状态缺乏明确布尔值。complete 仅表示排班及关联读取完整，不授予修改权限。 |

## 维护事件适用范围

依据 [P2 契约评审](modeling-p2-decisions.md)，MfgCalendarUpdateCalShiftMaint 按排班开始时间筛选子集。本视图用 Modeling GET 展开 MfgCalendarShifts 并在本地应用窗口规则。MfgCalendarMaint 和 MfgCalendarUpdateCalShiftMaint 均声明 CheckShiftAction，当前证据无法证明该事件独立持久化或保留窗口外排班。Shifts 主档维护沿用现有工厂工具。

[现场验收](calendar-window-summary.json)核对名称与 ID 两种定位。当前日历未返回排班，跨日、边界、重叠、工厂关联和并发变化由[离线测试](../tests/test_calendar_window.py)覆盖。后续在隔离环境取得非空样本后，需复核服务端时间偏移、班次标识、制造日期、窗口外明细保留、并发冲突及签名要求，再评估移动、覆盖或删除。此次未执行维护事件。

在项目根目录运行[只读验收脚本](../scripts/validate_calendar_window.py)可刷新汇总，仅保存统计与未知状态。

```powershell
venv/Scripts/python.exe scripts/validate_calendar_window.py 2026-12-13T00:00:00+08:00 2026-12-14T00:00:00+08:00
```
