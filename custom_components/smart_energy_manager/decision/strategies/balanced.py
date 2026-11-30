"""Balanced strategy: cost-aware charging during the cheap tariff window."""

from __future__ import annotations

from datetime import datetime, time

from ..base import Strategy
from ..context import DecisionContext
from ..plan import collapse_to_six, estimate_savings_uah
from ..signals import expected_deficit_kwh, risk_adjusted_pv_kwh, weather_risk
from ...const import DEFAULT_BAD_WEATHER_THRESHOLD, RecommendationCode, TariffType
from ...models import Plan, PlanSlot


class BalancedStrategy(Strategy):
    """Cost-aware plan built around the dual-tariff night window.

    Dual tariff (Deye TOU semantics: slot SoC is both the grid-charge target
    and the discharge floor):

    night_start → charge from grid. Target is 100 % when tomorrow's
                  risk-adjusted deficit is large, otherwise ``target_soc``
                  so the battery is held as an outage reserve at the cheap
                  rate instead of being drained overnight.
    night_end   → grid off, floor ``target_soc``: battery covers the morning
                  at the expensive rate, PV refills it during the day.
    sunset-1h   → floor ``min_soc``: discharge through the evening peak.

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

            full_charge = adj_deficit is not None and adj_deficit > grid_charge_threshold
            if full_charge:
                night_target = 100
                notes.append(
                    f"Deficit {adj_deficit:.1f} kWh expected tomorrow; charging to 100% during cheap window {window}"
                )
            else:
                night_target = ctx.target_soc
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

            def _slot(t: time, cheap: bool, day_floor: int, day_reason: RecommendationCode) -> PlanSlot:
                if cheap:
                    return PlanSlot(t, night_target, True, None, RecommendationCode.CHEAP_TARIFF)
                return PlanSlot(t, day_floor, False, None, day_reason)

            slots = [
                PlanSlot(night_start, night_target, True, None, RecommendationCode.CHEAP_TARIFF),
                PlanSlot(night_end, ctx.target_soc, False, None, RecommendationCode.PV_PRIORITY),
            ]
            for t in (time(0, 0), sunrise_plus1, time(12, 0)):
                slots.append(_slot(t, _in_cheap(t), ctx.target_soc, RecommendationCode.PV_PRIORITY))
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
