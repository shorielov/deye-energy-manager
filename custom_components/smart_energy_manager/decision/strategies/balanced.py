"""Balanced strategy: cost-aware charging during the cheap tariff window."""

from __future__ import annotations

import math
from datetime import datetime, time

from ..base import Strategy
from ..context import DecisionContext
from ..plan import collapse_to_six, estimate_savings_uah
from ..signals import expected_deficit_kwh, risk_adjusted_pv_kwh, weather_risk
from ...const import (
    DEFAULT_BAD_WEATHER_THRESHOLD,
    NIGHT_CHARGE_MARGIN,
    PV_COVER_FACTOR,
    PV_RAMP_HOURS,
    NightChargePolicy,
    RecommendationCode,
    TariffType,
)
from ...models import Plan, PlanSlot


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _night_need_kwh(
    consumption_kwh: float,
    pv_kwh: float,
    night_start: time,
    night_end: time,
    sunrise: time,
) -> float:
    """Energy the battery must hold at *night_end* to avoid day-rate imports.

    The larger of the day-rate deficit (load between night_end and night_start
    minus PV) and the morning bridge until PV covers the load.
    """
    load_kw = consumption_kwh / 24.0
    day_hours = ((_minutes(night_start) - _minutes(night_end)) % (24 * 60)) / 60.0
    day_deficit = max(load_kw * day_hours - pv_kwh, 0.0)
    bridge_hours = max(_minutes(sunrise) / 60.0 + PV_RAMP_HOURS - _minutes(night_end) / 60.0, 0.0)
    return round(max(day_deficit, load_kw * bridge_hours) * NIGHT_CHARGE_MARGIN, 2)


class BalancedStrategy(Strategy):
    """Cost-aware plan built around the dual-tariff night window.

    Dual tariff (Deye TOU semantics: slot SoC is both the grid-charge target
    and the discharge floor).  The cheap-window target follows
    ``ctx.night_charge_policy``:

    forecast          → charge to min_soc/reserve + energy the battery must
                        supply tomorrow (day-rate deficit after PV, or the
                        morning bridge until PV covers the load).  Day floor
                        is ``min_soc`` so the stored energy is actually used.
    skip_if_pv_covers → no grid charge when risk-adjusted PV covers tomorrow's
                        load with margin, otherwise like ``forecast``.
    fixed_reserve     → 100 % when tomorrow's risk-adjusted deficit is large,
                        otherwise ``night_reserve_soc`` (default ``target_soc``);
                        day floor ``target_soc``.

    The forecast policies fall back to ``fixed_reserve`` without forecast data.
    sunset-1h → floor ``min_soc``: discharge through the evening peak.

    For flat tariff, a single no-charge template is used.
    """

    name = "balanced"

    def evaluate(self, ctx: DecisionContext) -> Plan:  # noqa: D102
        now: datetime = ctx.now  # type: ignore[assignment]
        sun = ctx.sun
        sunrise = sun.sunrise if sun else time(6, 0)
        sunset = sun.sunset if sun else time(20, 0)
        sunrise_plus1 = time(min(sunrise.hour + 1, 23), sunrise.minute)
        sunset_minus1 = time(max(sunset.hour - 1, 0), sunset.minute)

        raw_deficit = expected_deficit_kwh(ctx.forecast)
        risk = weather_risk(ctx.forecast)
        adj_pv = risk_adjusted_pv_kwh(ctx.forecast)

        # Risk-adjusted deficit: use adj_pv if available, else raw tomorrow_kwh
        adj_deficit: float | None = None
        if ctx.forecast.consumption_tomorrow_kwh is not None:
            pv_for_deficit = adj_pv if adj_pv is not None else ctx.forecast.tomorrow_kwh
            if pv_for_deficit is not None:
                adj_deficit = round(ctx.forecast.consumption_tomorrow_kwh - pv_for_deficit, 3)

        # Lower full-charge threshold when weather risk is high
        grid_charge_threshold = 1.0 if risk > DEFAULT_BAD_WEATHER_THRESHOLD else 2.0

        dual = (
            ctx.tariff.tariff_type == TariffType.DUAL
            and ctx.tariff.night_start is not None
            and ctx.tariff.night_end is not None
        )

        notes: list[str] = []

        if not dual:
            if ctx.tariff.tariff_type == TariffType.FLAT:
                notes.append("Flat tariff: no grid charging scheduled")
            else:
                notes.append("Dual tariff window not configured; defaulting to PV-only mode")

            slots: list[PlanSlot] = [
                PlanSlot(time(0, 0), ctx.target_soc, False, None, RecommendationCode.PV_PRIORITY),
                PlanSlot(sunrise_plus1, ctx.target_soc, False, None, RecommendationCode.PV_PRIORITY),
                PlanSlot(time(12, 0), ctx.target_soc, False, None, RecommendationCode.PV_PRIORITY),
                PlanSlot(sunset_minus1, ctx.min_soc, False, None, RecommendationCode.HIGH_CONSUMPTION),
            ]
        else:
            night_start: time = ctx.tariff.night_start  # type: ignore[assignment]
            night_end: time = ctx.tariff.night_end  # type: ignore[assignment]
            window = f"{night_start.strftime('%H:%M')}–{night_end.strftime('%H:%M')}"

            policy = ctx.night_charge_policy
            consumption = ctx.forecast.consumption_tomorrow_kwh
            pv = adj_pv if adj_pv is not None else ctx.forecast.tomorrow_kwh
            use_forecast = (
                policy != NightChargePolicy.FIXED_RESERVE and consumption is not None and pv is not None
            )
            night_charge = True
            day_floor = ctx.target_soc
            night_reason = RecommendationCode.CHEAP_TARIFF

            if use_forecast:
                # Battery is meant to be used during the expensive day, so its day
                # floor is min_soc (the outage overlay raises it to the reserve).
                day_floor = ctx.min_soc
                floor = max(ctx.min_soc, ctx.outage_reserve_soc)
                if policy == NightChargePolicy.SKIP_IF_PV_COVERS and pv >= consumption * PV_COVER_FACTOR:
                    night_target = floor
                    night_charge = False
                    night_reason = RecommendationCode.NO_GRID_CHARGE
                    notes.append(
                        f"PV {pv:.1f} kWh covers consumption {consumption:.1f} kWh tomorrow; "
                        f"no grid charge during cheap window {window}"
                    )
                else:
                    need = _night_need_kwh(consumption, pv, night_start, night_end, sunrise)
                    night_target = min(100, math.ceil(floor + need / ctx.battery.capacity_kwh * 100))
                    notes.append(
                        f"Forecast: {need:.1f} kWh needed from battery tomorrow (PV {pv:.1f} kWh, "
                        f"load {consumption:.1f} kWh); charging to {night_target}% during cheap window {window}"
                    )
            else:
                reserve = ctx.night_reserve_soc if ctx.night_reserve_soc is not None else ctx.target_soc
                full_charge = adj_deficit is not None and adj_deficit > grid_charge_threshold
                if full_charge:
                    night_target = 100
                    notes.append(
                        f"Deficit {adj_deficit:.1f} kWh expected tomorrow; charging to 100% during cheap window {window}"
                    )
                else:
                    night_target = reserve
                    if adj_deficit is None:
                        notes.append(
                            f"Forecast data missing; holding reserve {night_target}% from grid during cheap window {window}"
                        )
                    else:
                        notes.append(
                            f"Deficit {adj_deficit:.1f} kWh too small for full charge; "
                            f"holding reserve {night_target}% from grid during cheap window {window}"
                        )

            def _in_cheap(t: time) -> bool:
                if night_start > night_end:  # wraps midnight, e.g. 23:00–07:00
                    return t >= night_start or t < night_end
                return night_start <= t < night_end

            def _slot(t: time, cheap: bool, floor_soc: int, day_reason: RecommendationCode) -> PlanSlot:
                if cheap:
                    return PlanSlot(t, night_target, night_charge, None, night_reason)
                return PlanSlot(t, floor_soc, False, None, day_reason)

            slots = [
                PlanSlot(night_start, night_target, night_charge, None, night_reason),
                PlanSlot(night_end, day_floor, False, None, RecommendationCode.PV_PRIORITY),
            ]
            for t in (time(0, 0), sunrise_plus1, time(12, 0)):
                slots.append(_slot(t, _in_cheap(t), day_floor, RecommendationCode.PV_PRIORITY))
            slots.append(
                _slot(sunset_minus1, _in_cheap(sunset_minus1), ctx.min_soc, RecommendationCode.HIGH_CONSUMPTION)
            )

        # Sort and deduplicate on start_time (explicit boundaries win over template times)
        slots.sort(key=lambda s: s.start_time.hour * 60 + s.start_time.minute)
        seen: set[time] = set()
        unique: list[PlanSlot] = []
        for slot in slots:
            if slot.start_time not in seen:
                seen.add(slot.start_time)
                unique.append(slot)

        unique = collapse_to_six(unique)

        if adj_pv is not None and ctx.forecast.tomorrow_kwh is not None and abs(adj_pv - ctx.forecast.tomorrow_kwh) > 1.0:
            notes.append(
                f"Risk-adjusted PV: {adj_pv:.1f} kWh (risk={risk:.0%}, raw={ctx.forecast.tomorrow_kwh:.1f} kWh)"
            )

        plan = Plan(
            slots=unique,
            generated_at=now,
            strategy=self.name,
            expected_balance_kwh=-raw_deficit if raw_deficit is not None else None,
            notes=notes,
        )
        plan.estimated_savings_uah = estimate_savings_uah(plan, ctx.tariff, raw_deficit)
        return plan
