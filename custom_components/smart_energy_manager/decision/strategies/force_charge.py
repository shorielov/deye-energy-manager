"""Force-charge strategy: charge the battery from grid immediately."""

from __future__ import annotations

from datetime import datetime, time

from ...const import FORCE_CHARGE_TARGET_SOC, RecommendationCode
from ...models import Plan, PlanSlot
from ..base import Strategy
from ..context import DecisionContext
from ..plan import collapse_to_six


class ForceChargeStrategy(Strategy):
    """Grid-charge to FORCE_CHARGE_TARGET_SOC in every slot, overriding the mode."""

    name = "force_charge"

    def evaluate(self, ctx: DecisionContext) -> Plan:  # noqa: D102
        now: datetime = ctx.now  # type: ignore[assignment]
        slots = collapse_to_six(
            [
                PlanSlot(
                    time(0, 0), FORCE_CHARGE_TARGET_SOC, True, None, RecommendationCode.FORCE_CHARGE
                )
            ]
        )
        return Plan(
            slots=slots,
            generated_at=now,
            strategy=self.name,
            notes=[f"Manual charge: charging from grid to {FORCE_CHARGE_TARGET_SOC}%"],
        )
