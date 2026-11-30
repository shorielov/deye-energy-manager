"""DecisionContext: all inputs the decision engine needs, no I/O."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time

from ..const import EnergyMode, NightChargePolicy
from ..models import (
    BalanceConfig,
    BatteryConfig,
    ForecastSnapshot,
    OutageWindow,
    TariffConfig,
    TelemetrySnapshot,
)


@dataclass(slots=True)
class SunTimes:
    """Approximate sunrise and sunset for the planning day (local time)."""

    sunrise: time
    sunset: time


@dataclass(slots=True)
class DecisionContext:
    """Immutable snapshot of everything the decision engine needs.

    Passed by the coordinator; the engine is pure – no I/O, no hass.
    """

    telemetry: TelemetrySnapshot
    forecast: ForecastSnapshot
    tariff: TariffConfig
    battery: BatteryConfig
    mode: EnergyMode
    now: object  # datetime, typed as object to keep pure module free of tz import
    min_soc: int = 20
    target_soc: int = 80
    sun: SunTimes | None = None
    balance: BalanceConfig | None = None
    balance_requested: bool = False
    balance_imbalance: float | None = None
    balance_last_run: object | None = None  # datetime | None
    force_charge: bool = False
    outages: list[OutageWindow] = field(default_factory=list)
    outage_reserve_soc: int = 0
    grid_available: bool | None = None
    night_charge_policy: NightChargePolicy = NightChargePolicy.FORECAST
    night_reserve_soc: int | None = None  # fixed_reserve policy; None → target_soc
