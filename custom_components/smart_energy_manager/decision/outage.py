"""Grid-outage overlay applied on top of any strategy plan.

Deye TOU slots are a 24 h time-of-day schedule, so scheduled outages from the
next day are projected onto it relative to the earliest overlay boundary.
For every outage window:

pre_start → charge from grid to the SoC needed to ride through the outage
start     → floor ``max(min_soc, reserve)``: battery is allowed to discharge
end       → back to whatever the base plan had at that time

Overlay boundaries are protected; base-plan slots are merged or dropped
first when the 6-slot limit is exceeded.  Outages that don't fit are left
for a later update (the plan is recomputed every scan).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ..const import (
    DEFAULT_OUTAGE_LOAD_KW,
    OUTAGE_ENERGY_MARGIN,
    OUTAGE_HORIZON_H,
    OUTAGE_MERGE_GAP_MIN,
    OUTAGE_PRECHARGE_H,
    RecommendationCode,
)
from ..models import OutageWindow, Plan, PlanSlot
from .context import DecisionContext
from .plan import collapse_to_six

_DAY_MIN = 24 * 60
_MAX_SLOTS = 6


@dataclass(slots=True)
class _Anchored:
    slot: PlanSlot
    protected: bool


def outage_floor_soc(ctx: DecisionContext) -> int:
    """Lowest SoC the battery may reach during an outage."""
    return max(ctx.min_soc, ctx.outage_reserve_soc)


def outage_load_kw(ctx: DecisionContext) -> float:
    """Average household load used to size the pre-outage charge."""
    daily = ctx.forecast.consumption_tomorrow_kwh or ctx.forecast.consumption_today_kwh
    if daily is not None and daily > 0:
        return daily / 24.0
    if ctx.telemetry.home_consumption_kw is not None and ctx.telemetry.home_consumption_kw > 0:
        return ctx.telemetry.home_consumption_kw
    return DEFAULT_OUTAGE_LOAD_KW


def outage_required_soc(ctx: DecisionContext, window: OutageWindow) -> int:
    """SoC needed at outage start to cover the whole window above the floor."""
    hours = max((window.end - window.start).total_seconds() / 3600.0, 0.0)
    kwh = outage_load_kw(ctx) * hours * OUTAGE_ENERGY_MARGIN
    soc = outage_floor_soc(ctx) + kwh / ctx.battery.capacity_kwh * 100.0
    return min(100, math.ceil(soc))


def upcoming_outages(ctx: DecisionContext) -> list[OutageWindow]:
    """Outages overlapping the next ``OUTAGE_HORIZON_H`` hours, merged and sorted."""
    now: datetime = ctx.now  # type: ignore[assignment]
    horizon = now + timedelta(hours=OUTAGE_HORIZON_H)
    windows = sorted(
        (w for w in ctx.outages if w.end > now and w.start < horizon and w.end > w.start),
        key=lambda w: w.start,
    )
    merged: list[OutageWindow] = []
    gap = timedelta(minutes=OUTAGE_MERGE_GAP_MIN)
    for w in windows:
        if merged and w.start - merged[-1].end < gap:
            last = merged[-1]
            merged[-1] = OutageWindow(last.start, max(last.end, w.end), last.summary)
        else:
            merged.append(w)
    return merged


def _tod_min(dt: datetime) -> int:
    return dt.hour * 60 + dt.minute


def _slot_min(s: PlanSlot) -> int:
    return s.start_time.hour * 60 + s.start_time.minute


def _floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def _active_at(base: list[PlanSlot], minute: int) -> PlanSlot:
    """Base slot in effect at *minute* of day (TOU schedule wraps at midnight)."""
    active = base[-1]
    for s in base:
        if _slot_min(s) <= minute:
            active = s
    return active


def _with(slot: PlanSlot, at: datetime) -> PlanSlot:
    return replace(slot, start_time=at.time().replace(second=0, microsecond=0))


def _reduce(slots: list[_Anchored]) -> list[PlanSlot]:
    """Shrink to ≤ 6 slots, never dropping protected overlay boundaries."""
    items = sorted(slots, key=lambda a: _slot_min(a.slot))

    def _same(a: PlanSlot, b: PlanSlot) -> bool:
        return a.target_soc == b.target_soc and a.charge_from_grid == b.charge_from_grid

    # 1. Drop slots identical to their (circular) predecessor – no behaviour change.
    changed = True
    while len(items) > _MAX_SLOTS and changed:
        changed = False
        for i in range(len(items)):
            if _same(items[i - 1].slot, items[i].slot):
                items.pop(i)
                changed = True
                break

    # 2. Drop the unprotected base slot whose removal changes behaviour least:
    #    its predecessor takes over, so weigh the SoC / grid-charge difference
    #    by how long that span lasts.
    while len(items) > _MAX_SLOTS:
        candidates = []
        for i, a in enumerate(items):
            if a.protected:
                continue
            prev = items[i - 1].slot
            duration = (_slot_min(items[(i + 1) % len(items)].slot) - _slot_min(a.slot)) % _DAY_MIN
            diff = abs(prev.target_soc - a.slot.target_soc) + (
                100 if prev.charge_from_grid != a.slot.charge_from_grid else 0
            )
            candidates.append((duration * (diff + 1), i))
        if not candidates:
            items = items[:_MAX_SLOTS]
            break
        _, idx = min(candidates)
        items.pop(idx)

    return [a.slot for a in items]


def _apply_schedule(plan: Plan, ctx: DecisionContext, notes: list[str]) -> list[PlanSlot]:
    now: datetime = ctx.now  # type: ignore[assignment]
    windows = upcoming_outages(ctx)
    if not windows:
        return plan.slots

    base = sorted(plan.slots, key=_slot_min)
    floor = outage_floor_soc(ctx)
    precharge = timedelta(hours=OUTAGE_PRECHARGE_H)

    # Stable anchor: boundaries in the past (ongoing outage / running pre-charge)
    # keep their real times so the plan hash doesn't change every minute.
    segments: list[tuple[datetime, datetime, PlanSlot]] = []
    boundaries: set[int] = set()
    restore_points: list[datetime] = []
    prev_end: datetime | None = None
    origin: datetime | None = None
    deferred = 0

    for idx, w in enumerate(windows):
        start = _floor_minute(w.start)
        end = _floor_minute(w.end)
        required = outage_required_soc(ctx, w)

        # A future window ending beyond now+24h would wrap onto the current
        # time of day and apply a day early; plan it on a later update.
        if w.start > now and w.end > now + timedelta(hours=OUTAGE_HORIZON_H):
            deferred = len(windows) - idx
            break

        pre_start: datetime | None = None
        if w.start > now:
            pre_start = _floor_minute(max(w.start - precharge, prev_end or w.start - precharge))
            if pre_start >= start:
                pre_start = None

        first = pre_start or start
        win_origin = origin or first
        timeline_end = win_origin + timedelta(hours=24)
        if first >= timeline_end:
            deferred = len(windows) - idx
            break
        end = min(end, timeline_end)

        new_bounds = {_tod_min(start)}
        if pre_start is not None:
            new_bounds.add(_tod_min(pre_start))
        if end < timeline_end:
            new_bounds.add(_tod_min(end))
        if len(boundaries | new_bounds) > _MAX_SLOTS:
            deferred = len(windows) - idx
            break

        origin = win_origin
        boundaries |= new_bounds

        if pre_start is not None:
            span_from, span_to = _tod_min(pre_start), _tod_min(start)
            span_len = (span_to - span_from) % _DAY_MIN
            covered = [_active_at(base, span_from)] + [
                s for s in base if (_slot_min(s) - span_from) % _DAY_MIN < span_len
            ]
            target = max([required] + [s.target_soc for s in covered])
            pre_slot = PlanSlot(
                pre_start.time(), target, True, None, RecommendationCode.OUTAGE_PRECHARGE
            )
            segments.append((pre_start, start, pre_slot))
            notes.append(
                f"Scheduled outage {start.strftime('%H:%M')}–{end.strftime('%H:%M')}: "
                f"pre-charging to {target}% from {pre_start.strftime('%H:%M')}"
            )
        else:
            notes.append(
                f"Outage in progress until {end.strftime('%H:%M')}: "
                f"battery may discharge to {floor}%"
            )
        out_slot = PlanSlot(start.time(), floor, False, None, RecommendationCode.OUTAGE_EXPECTED)
        segments.append((start, end, out_slot))
        if end < timeline_end:
            restore_points.append(end)
        prev_end = end

    if deferred:
        notes.append(f"{deferred} later outage(s) not planned yet (6 TOU slot limit)")
    if not segments or origin is None:
        return plan.slots

    origin_min = _tod_min(origin)

    def _rel(minute: int) -> int:
        return (minute - origin_min) % _DAY_MIN

    seg_ranges = [
        (_rel(_tod_min(a)), _rel(_tod_min(a)) + int((b - a).total_seconds() // 60))
        for a, b, _ in segments
    ]
    starts = {_tod_min(a) for a, _, _ in segments}

    result: list[_Anchored] = [_Anchored(_with(slot, a), True) for a, _, slot in segments]
    for point in restore_points:
        if _tod_min(point) not in starts:
            result.append(_Anchored(_with(_active_at(base, _tod_min(point)), point), True))
    covered_mins = starts | {_tod_min(p) for p in restore_points}
    for s in base:
        m = _slot_min(s)
        if m in covered_mins or any(lo <= _rel(m) < hi for lo, hi in seg_ranges):
            continue
        result.append(_Anchored(s, False))

    return _reduce(result)


def apply_outage_overlay(plan: Plan, ctx: DecisionContext) -> Plan:
    """Return *plan* adjusted for scheduled outages, outage reserve and grid loss."""
    notes = list(plan.notes)
    slots = _apply_schedule(plan, ctx, notes)

    reserve = ctx.outage_reserve_soc
    if reserve > ctx.min_soc:
        raised = [replace(s, target_soc=reserve) if s.target_soc < reserve else s for s in slots]
        if raised != slots:
            notes.append(f"Outage reserve: battery is kept at ≥ {reserve}%")
        slots = raised

    if ctx.grid_available is False:
        now: datetime = ctx.now  # type: ignore[assignment]
        scheduled = any(w.start <= now < w.end for w in ctx.outages)
        notes.append(
            "Grid is down (scheduled outage)" if scheduled else "Grid is down (unscheduled outage)"
        )

    if slots is plan.slots and notes == plan.notes:
        return plan
    return replace(plan, slots=collapse_to_six(slots), notes=notes)
