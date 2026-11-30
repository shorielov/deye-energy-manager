"""Tests for the grid-outage plan overlay."""

from __future__ import annotations

from datetime import datetime, time

from custom_components.smart_energy_manager.const import EnergyMode, RecommendationCode, TariffType
from custom_components.smart_energy_manager.decision import decide
from custom_components.smart_energy_manager.decision.context import DecisionContext
from custom_components.smart_energy_manager.models import (
    BatteryConfig,
    ForecastSnapshot,
    OutageWindow,
    TariffConfig,
    TelemetrySnapshot,
)


def _dt(h: int, m: int = 0, day: int = 15) -> datetime:
    return datetime(2024, 1, day, h, m)


def _ctx(
    outages: list[tuple[datetime, datetime]] | None = None,
    *,
    now: datetime | None = None,
    reserve: int = 0,
    grid_available: bool | None = None,
    force_charge: bool = False,
) -> DecisionContext:
    # 36 kWh/day → 1.5 kW average load; 10 kWh battery.
    return DecisionContext(
        telemetry=TelemetrySnapshot(battery_soc=50.0),
        forecast=ForecastSnapshot(tomorrow_kwh=5.0, consumption_tomorrow_kwh=36.0),
        tariff=TariffConfig(tariff_type=TariffType.FLAT, flat_rate=4.32),
        battery=BatteryConfig(capacity_kwh=10.0),
        mode=EnergyMode.BALANCED,
        now=now or _dt(10),
        min_soc=20,
        target_soc=80,
        outages=[OutageWindow(a, b) for a, b in (outages or [])],
        outage_reserve_soc=reserve,
        grid_available=grid_available,
        force_charge=force_charge,
    )


def _slot_at(plan, t: time):
    return next(s for s in plan.slots if s.start_time == t)


def test_no_outages_plan_untouched():
    plan = decide(_ctx())
    assert not any(
        s.reason in (RecommendationCode.OUTAGE_PRECHARGE, RecommendationCode.OUTAGE_EXPECTED)
        for s in plan.slots
    )


def test_upcoming_outage_precharges_then_discharges_then_restores():
    plan = decide(_ctx([(_dt(14), _dt(18))]))

    assert len(plan.slots) == 6
    times = [s.start_time for s in plan.slots]
    assert times == sorted(times) and len(set(times)) == 6

    pre = _slot_at(plan, time(12, 0))
    # 20 % floor + 1.5 kW × 4 h × 1.15 / 10 kWh = 89 %
    assert pre.charge_from_grid and pre.target_soc == 89
    assert pre.reason == RecommendationCode.OUTAGE_PRECHARGE

    during = _slot_at(plan, time(14, 0))
    assert not during.charge_from_grid and during.target_soc == 20
    assert during.reason == RecommendationCode.OUTAGE_EXPECTED

    after = _slot_at(plan, time(18, 0))
    assert not after.charge_from_grid and after.target_soc == 80
    assert any("pre-charging to 89%" in n for n in plan.notes)


def test_plan_is_stable_while_precharging():
    """Recomputing during pre-charge must not shift slots (avoids inverter rewrites)."""
    outage = [(_dt(14), _dt(18))]
    before = decide(_ctx(outage, now=_dt(10)))
    during = decide(_ctx(outage, now=_dt(12, 37)))
    assert before.slots == during.slots


def test_ongoing_outage_has_no_precharge():
    plan = decide(_ctx([(_dt(9), _dt(12))], now=_dt(10)))
    assert not any(s.reason == RecommendationCode.OUTAGE_PRECHARGE for s in plan.slots)
    assert _slot_at(plan, time(9, 0)).target_soc == 20
    assert _slot_at(plan, time(12, 0)).target_soc == 80


def test_outage_tomorrow_morning_maps_to_time_of_day():
    plan = decide(_ctx([(_dt(6, day=16), _dt(9, day=16))], now=_dt(22)))
    assert _slot_at(plan, time(4, 0)).charge_from_grid
    assert _slot_at(plan, time(6, 0)).target_soc == 20
    assert not _slot_at(plan, time(9, 0)).charge_from_grid


def test_outage_tomorrow_overlapping_current_time_is_deferred():
    """Tue 12–16 seen on Mon 13:00 must not put today's 13:00 into the outage slot."""
    plan = decide(_ctx([(_dt(12, day=16), _dt(16, day=16))], now=_dt(13)))
    assert not any(
        s.reason in (RecommendationCode.OUTAGE_PRECHARGE, RecommendationCode.OUTAGE_EXPECTED)
        for s in plan.slots
    )
    assert any("1 later outage" in n for n in plan.notes)

    later = decide(_ctx([(_dt(12, day=16), _dt(16, day=16))], now=_dt(16, 5)))
    assert _slot_at(later, time(10, 0)).charge_from_grid
    assert _slot_at(later, time(12, 0)).target_soc == 20


def test_back_to_back_outages_fit_slot_limit_and_defer_rest():
    plan = decide(
        _ctx([(_dt(12), _dt(14)), (_dt(16), _dt(18)), (_dt(20), _dt(22))])
    )
    assert len(plan.slots) == 6
    assert _slot_at(plan, time(10, 0)).charge_from_grid
    assert _slot_at(plan, time(12, 0)).target_soc == 20
    # Between outages the battery is recharged for the next one.
    between = _slot_at(plan, time(14, 0))
    assert between.charge_from_grid and between.reason == RecommendationCode.OUTAGE_PRECHARGE
    assert _slot_at(plan, time(16, 0)).target_soc == 20
    assert any("1 later outage" in n for n in plan.notes)


def test_close_windows_are_merged():
    plan = decide(_ctx([(_dt(14), _dt(16)), (_dt(16, 15), _dt(18))]))
    assert not any(s.start_time == time(16, 15) for s in plan.slots)
    assert _slot_at(plan, time(14, 0)).target_soc == 20
    assert _slot_at(plan, time(18, 0)).target_soc == 80


def test_outage_reserve_raises_every_floor():
    plan = decide(_ctx(reserve=40))
    assert all(s.target_soc >= 40 for s in plan.slots)
    assert any("Outage reserve" in n for n in plan.notes)


def test_reserve_is_outage_floor():
    plan = decide(_ctx([(_dt(14), _dt(18))], reserve=40))
    assert _slot_at(plan, time(14, 0)).target_soc == 40
    assert _slot_at(plan, time(12, 0)).target_soc == 100


def test_grid_down_note_distinguishes_unscheduled():
    unscheduled = decide(_ctx(grid_available=False))
    scheduled = decide(_ctx([(_dt(9), _dt(12))], grid_available=False))
    assert any("unscheduled" in n for n in unscheduled.notes)
    assert any("(scheduled outage)" in n for n in scheduled.notes)


def test_force_charge_is_not_overlaid():
    plan = decide(_ctx([(_dt(14), _dt(18))], reserve=40, force_charge=True))
    assert plan.strategy == "force_charge"
    assert all(s.charge_from_grid and s.target_soc == 100 for s in plan.slots)
