"""Coordinator for Smart Energy Manager."""

from __future__ import annotations

import logging
import statistics
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AUTO_APPLY_RECOMMENDATIONS,
    CONF_BALANCE_ALLOW_GRID,
    CONF_BALANCE_COOLDOWN_DAYS,
    CONF_BALANCE_IMBALANCE_ENTITY,
    CONF_BALANCE_MAX_CHARGE_W,
    CONF_BALANCE_MAX_RUNTIME_H,
    CONF_BALANCE_STOP_THRESHOLD,
    CONF_BALANCE_TARGET_SOC,
    CONF_BALANCE_TRIGGER_THRESHOLD,
    CONF_BALANCE_VOLTAGE_V,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_POWER_ENTITY,
    CONF_BATTERY_SOC_ENTITY,
    CONF_BATTERY_TEMPERATURE_ENTITY,
    CONF_DAY_RATE,
    CONF_FLAT_RATE,
    CONF_FORECAST_PEAK_TODAY_ENTITY,
    CONF_FORECAST_PEAK_TOMORROW_ENTITY,
    CONF_FORECAST_REMAINING_ENTITY,
    CONF_FORECAST_TODAY_ENTITY,
    CONF_FORECAST_TOMORROW_ENTITY,
    CONF_GRID_STATUS_ENTITY,
    CONF_OUTAGE_CALENDAR_ENTITY,
    CONF_OUTAGE_RESERVE_SOC,
    CONF_PV_PEAK_KW,
    CONF_GRID_EXPORT_ENTITY,
    CONF_GRID_IMPORT_ENTITY,
    CONF_HOME_CONSUMPTION_ENTITY,
    CONF_INVERTER_ADAPTER,
    CONF_MIN_SOC_OVERRIDE,
    CONF_MODE,
    CONF_NIGHT_CHARGE_POLICY,
    CONF_NIGHT_END,
    CONF_NIGHT_RATE,
    CONF_NIGHT_RESERVE_SOC,
    CONF_NIGHT_START,
    CONF_PV_GENERATION_TODAY_ENTITY,
    CONF_PV_POWER_ENTITY,
    CONF_SCAN_INTERVAL_SECONDS,
    CONF_SMART_LOAD_TODAY_ENTITY,
    CONF_SOLARMAN_DEVICE_NAME,
    CONF_SUNSYNK_ENTITY_PREFIX,
    CONF_TARGET_SOC_OVERRIDE,
    CONF_TARIFF_TYPE,
    CONF_TODAY_LOAD_CONSUMPTION_ENTITY,
    ConsumptionSource,
    DEFAULT_BALANCE_ALLOW_GRID,
    DEFAULT_BALANCE_COOLDOWN_DAYS,
    DEFAULT_BALANCE_MAX_CHARGE_W,
    DEFAULT_BALANCE_MAX_RUNTIME_H,
    DEFAULT_BALANCE_STOP_THRESHOLD,
    DEFAULT_BALANCE_TARGET_SOC,
    DEFAULT_BALANCE_TRIGGER_THRESHOLD,
    DEFAULT_BALANCE_VOLTAGE_V,
    DEFAULT_BATTERY_TEMPERATURE_C,
    DEFAULT_MIN_SOC,
    DEFAULT_OUTAGE_RESERVE_SOC,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DEFAULT_TARGET_SOC,
    DOMAIN,
    EnergyMode,
    FORCE_CHARGE_MAX_RUNTIME_H,
    FORCE_CHARGE_TARGET_SOC,
    GRID_VOLTAGE_MIN_V,
    InverterAdapterType,
    NightChargePolicy,
    OUTAGE_HORIZON_H,
    TariffType,
)
from .consumption_forecast import ConsumptionForecaster
from .pv_baseline import PvBaselineForecaster
from .decision import decide
from .decision.context import DecisionContext, SunTimes
from .decision.outage import outage_required_soc, upcoming_outages
from .decision.signals import weather_risk
from .models import (
    BalanceConfig,
    BatteryConfig,
    EnergyState,
    ForecastSnapshot,
    OutageWindow,
    Plan,
    Recommendation,
    TariffConfig,
    TelemetrySnapshot,
)

_LOGGER = logging.getLogger(__name__)

# Unit-conversion scale factors to normalise sensor values to kW or kWh.
_POWER_SCALE: dict[str, float] = {"mW": 1e-6, "W": 1e-3, "kW": 1.0, "MW": 1e3}
_ENERGY_SCALE: dict[str, float] = {"Wh": 1e-3, "kWh": 1.0, "MWh": 1e3}
_UNIT_SCALE: dict[str, dict[str, float]] = {"kW": _POWER_SCALE, "kWh": _ENERGY_SCALE}


def _float_state(
    hass: HomeAssistant,
    entity_id: str | None,
    expected_unit: str | None = None,
) -> float | None:
    """Read a state and coerce it to float, converting units when *expected_unit* is given.

    When *expected_unit* is ``"kW"`` or ``"kWh"``, the entity's
    ``unit_of_measurement`` attribute is read and the value is scaled to the
    expected unit (e.g. ``W → kW``, ``Wh → kWh``).  Entities that report no
    unit, or an unrecognised unit, are returned as-is with a debug log.
    """

    if not entity_id:
        return None

    state = hass.states.get(entity_id)
    if state is None or state.state in {"unknown", "unavailable"}:
        return None

    try:
        value = float(state.state)
    except ValueError:
        _LOGGER.debug("Unable to parse %s=%s as float", entity_id, state.state)
        return None

    if expected_unit is None:
        return value

    actual_unit: str | None = state.attributes.get("unit_of_measurement")
    if actual_unit is None or actual_unit == expected_unit:
        return value

    scale_map = _UNIT_SCALE.get(expected_unit)
    if scale_map is None:
        return value

    factor = scale_map.get(actual_unit)
    if factor is None:
        _LOGGER.debug(
            "Unknown unit '%s' for %s (expected %s), using raw value",
            actual_unit,
            entity_id,
            expected_unit,
        )
        return value

    return value * factor


MIN_EXTRAPOLATION_HOURS = 3.0


def _extrapolate_daily_kwh(today_kwh: float, hours_elapsed: float) -> float | None:
    """Project a full-day total from today's counter, or None when too early.

    Right after midnight the divisor is tiny (and Deye counters may reset late),
    which would blow a few kWh up into a >100 kWh forecast.
    """

    if hours_elapsed < MIN_EXTRAPOLATION_HOURS:
        return None
    return round(today_kwh * 24.0 / hours_elapsed, 3)


class SmartEnergyCoordinator(DataUpdateCoordinator[EnergyState]):
    """Fetch and normalize telemetry for Smart Energy Manager."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        """Initialize the coordinator."""

        self.config_entry = config_entry
        scan_interval_seconds = config_entry.options.get(
            CONF_SCAN_INTERVAL_SECONDS,
            config_entry.data.get(CONF_SCAN_INTERVAL_SECONDS, DEFAULT_SCAN_INTERVAL_SECONDS),
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL if scan_interval_seconds == DEFAULT_SCAN_INTERVAL_SECONDS else None,
        )
        if scan_interval_seconds != DEFAULT_SCAN_INTERVAL_SECONDS:
            self.update_interval = DEFAULT_SCAN_INTERVAL.__class__(seconds=scan_interval_seconds)

        self._telemetry_history: deque[TelemetrySnapshot] = deque(maxlen=24 * 60)
        self._consumption_forecaster = ConsumptionForecaster(hass)
        self._pv_baseline = PvBaselineForecaster(hass)
        self._last_applied_plan_hash: int | None = None
        self._balance_requested: bool = False
        self._balance_last_run: datetime | None = None
        self._force_charge_until: datetime | None = None
        self._force_charge_restore_pending: bool = False

    async def _async_update_data(self) -> EnergyState:
        """Fetch states from Home Assistant and build a normalized payload."""

        telemetry = TelemetrySnapshot(
            battery_soc=_float_state(self.hass, self._get_value(CONF_BATTERY_SOC_ENTITY)),
            battery_power_kw=_float_state(self.hass, self._get_value(CONF_BATTERY_POWER_ENTITY), "kW"),
            battery_temperature_c=_float_state(self.hass, self._get_value(CONF_BATTERY_TEMPERATURE_ENTITY))
            or DEFAULT_BATTERY_TEMPERATURE_C,
            pv_power_kw=_float_state(self.hass, self._get_value(CONF_PV_POWER_ENTITY), "kW"),
            pv_generation_today_kwh=_float_state(self.hass, self._get_value(CONF_PV_GENERATION_TODAY_ENTITY), "kWh"),
            grid_import_kwh=_float_state(self.hass, self._get_value(CONF_GRID_IMPORT_ENTITY), "kWh"),
            grid_export_kwh=_float_state(self.hass, self._get_value(CONF_GRID_EXPORT_ENTITY), "kWh"),
            home_consumption_kw=_float_state(self.hass, self._get_value(CONF_HOME_CONSUMPTION_ENTITY), "kW"),
            today_load_consumption_kwh=_float_state(self.hass, self._get_value(CONF_TODAY_LOAD_CONSUMPTION_ENTITY), "kWh"),
            smart_load_today_kwh=_float_state(self.hass, self._get_value(CONF_SMART_LOAD_TODAY_ENTITY), "kWh"),
            updated_at=datetime.now(UTC),
        )

        if telemetry.battery_soc is None:
            raise UpdateFailed("Battery SOC entity returned no usable state")

        force_charge_active = self._update_force_charge_state(telemetry.battery_soc)
        # Grid-charging samples are flagged so they don't inflate the consumption forecast
        telemetry = replace(
            telemetry,
            grid_charging=force_charge_active or self._applied_plan_charging_now(),
        )

        self._telemetry_history.append(telemetry)

        # --- Consumption forecast: priority chain ---
        # 1) Statistics-based baseline (recorder, survives restarts)
        stats_tomorrow, stats_confidence = await self._consumption_forecaster.async_estimate(
            self._get_value(CONF_TODAY_LOAD_CONSUMPTION_ENTITY),
            self._get_value(CONF_SMART_LOAD_TODAY_ENTITY),
        )

        # 2) Power-history-based fallback
        pw_today, pw_tomorrow, pw_confidence = self._estimate_consumption_forecast()

        # Live baseline for today (ground truth when energy counters are configured)
        if telemetry.today_load_consumption_kwh is not None:
            smart = telemetry.smart_load_today_kwh or 0.0
            live_baseline_today = max(telemetry.today_load_consumption_kwh - smart, 0.0)
        else:
            live_baseline_today = None

        # Resolve tomorrow forecast and source
        if stats_tomorrow is not None:
            consumption_tomorrow = stats_tomorrow
            consumption_confidence = stats_confidence
            consumption_source = ConsumptionSource.STATISTICS
        elif pw_tomorrow is not None:
            consumption_tomorrow = pw_tomorrow
            consumption_confidence = pw_confidence
            consumption_source = ConsumptionSource.POWER_HISTORY
        else:
            consumption_tomorrow = None
            consumption_confidence = None
            consumption_source = ConsumptionSource.NONE

        # 3) Live-counter extrapolation: when tomorrow is unknown, project today's pace
        if consumption_tomorrow is None and live_baseline_today is not None:
            _now = dt_util.now()
            projected = _extrapolate_daily_kwh(live_baseline_today, _now.hour + _now.minute / 60.0)
            if projected is not None:
                consumption_tomorrow = projected
                consumption_confidence = 0.3
                consumption_source = ConsumptionSource.FALLBACK

        # Resolve today consumption: live baseline beats power-based estimate
        consumption_today = live_baseline_today if live_baseline_today is not None else pw_today

        forecast = ForecastSnapshot(
            today_kwh=_float_state(self.hass, self._get_value(CONF_FORECAST_TODAY_ENTITY), "kWh"),
            tomorrow_kwh=_float_state(self.hass, self._get_value(CONF_FORECAST_TOMORROW_ENTITY), "kWh"),
            remaining_today_kwh=_float_state(self.hass, self._get_value(CONF_FORECAST_REMAINING_ENTITY), "kWh"),
            consumption_today_kwh=consumption_today,
            consumption_tomorrow_kwh=consumption_tomorrow,
            consumption_confidence=consumption_confidence,
            consumption_source=consumption_source,
        )
        forecast = replace(
            forecast,
            confidence=self._estimate_forecast_confidence(forecast),
            degrading=self._is_forecast_degrading(forecast),
        )

        # PV baseline / peak reference
        _pv_now = datetime.now(UTC)
        peak_today_w = _float_state(self.hass, self._get_value(CONF_FORECAST_PEAK_TODAY_ENTITY))
        peak_tomorrow_w = _float_state(self.hass, self._get_value(CONF_FORECAST_PEAK_TOMORROW_ENTITY))
        peak_ref_w, _peak_samples = await self._pv_baseline.async_peak_reference_w(
            self._get_value(CONF_FORECAST_PEAK_TODAY_ENTITY), _pv_now
        )
        pv_peak_kw = self._safe_float(self._get_value(CONF_PV_PEAK_KW))
        if peak_ref_w is None and pv_peak_kw is not None:
            peak_ref_w = pv_peak_kw * 1000.0 * 0.85
        baseline_kwh, baseline_samples = await self._pv_baseline.async_baseline_kwh(
            self._get_value(CONF_FORECAST_TODAY_ENTITY), _pv_now
        )
        forecast = replace(
            forecast,
            peak_today_w=peak_today_w,
            peak_tomorrow_w=peak_tomorrow_w,
            peak_reference_w=peak_ref_w,
            baseline_kwh=baseline_kwh,
            baseline_samples=baseline_samples,
        )

        tariff = self._build_tariff_config()
        battery = self._build_battery_config()
        balance = self._build_balance_config()
        min_soc = self._safe_int(self._get_value(CONF_MIN_SOC_OVERRIDE)) or DEFAULT_MIN_SOC
        target_soc = self._safe_int(self._get_value(CONF_TARGET_SOC_OVERRIDE)) or DEFAULT_TARGET_SOC
        mode = EnergyMode(self._get_value(CONF_MODE) or EnergyMode.BALANCED)

        balance_imbalance = _float_state(self.hass, self._get_value(CONF_BALANCE_IMBALANCE_ENTITY))

        # Auto-arm balance request when in BALANCING mode and imbalance crosses trigger
        if (
            mode == EnergyMode.BALANCING
            and balance_imbalance is not None
            and balance_imbalance >= balance.trigger_threshold
            and not self._balance_requested
        ):
            self._balance_requested = True

        sun_times = self._get_sun_times()
        now_local = dt_util.now()
        outages = await self._async_fetch_outages(now_local)
        grid_available = self._grid_available()
        outage_reserve = self._safe_int(self._get_value(CONF_OUTAGE_RESERVE_SOC)) or DEFAULT_OUTAGE_RESERVE_SOC
        try:
            night_policy = NightChargePolicy(self._get_value(CONF_NIGHT_CHARGE_POLICY) or NightChargePolicy.FORECAST)
        except ValueError:
            night_policy = NightChargePolicy.FORECAST
        ctx = DecisionContext(
            telemetry=telemetry,
            forecast=forecast,
            tariff=tariff,
            battery=battery,
            mode=mode,
            now=now_local,
            min_soc=min_soc,
            target_soc=target_soc,
            sun=sun_times,
            balance=balance,
            balance_requested=self._balance_requested,
            balance_imbalance=balance_imbalance,
            balance_last_run=self._balance_last_run,
            force_charge=force_charge_active,
            outages=outages,
            outage_reserve_soc=outage_reserve,
            grid_available=grid_available,
            night_charge_policy=night_policy,
            night_reserve_soc=self._safe_int(self._get_value(CONF_NIGHT_RESERVE_SOC)),
        )
        try:
            plan = decide(ctx)
        except Exception:
            _LOGGER.exception("Strategy evaluation failed; aborting update")
            raise UpdateFailed("Strategy evaluation failed")
        recommendation = self._recommendation_from_plan(plan, ctx)
        upcoming = upcoming_outages(ctx)

        state = EnergyState(
            telemetry=telemetry,
            forecast=forecast,
            recommendation=recommendation,
            tariff=tariff,
            battery=battery,
            last_update_success=True,
            plan=plan,
            balance_requested=self._balance_requested,
            balance_imbalance=balance_imbalance,
            balance_last_run=self._balance_last_run,
            force_charge_active=force_charge_active,
            force_charge_until=self._force_charge_until,
            outages=upcoming,
            next_outage_required_soc=outage_required_soc(ctx, upcoming[0]) if upcoming else None,
            grid_available=grid_available,
        )

        # Clear balance_requested once imbalance drops below stop threshold
        if (
            mode == EnergyMode.BALANCING
            and self._balance_requested
            and balance_imbalance is not None
            and balance_imbalance < balance.stop_threshold
        ):
            self._balance_requested = False
            self._balance_last_run = datetime.now(UTC)
            _LOGGER.info(
                "Battery balancing complete: imbalance %.3f < stop threshold %.3f",
                balance_imbalance, balance.stop_threshold,
            )

        # A manual charge (and restoring the normal plan after it) is written
        # whenever an adapter is configured, even with auto-apply disabled.
        # While the grid is down nothing is written; pending writes resume after.
        if grid_available is False:
            _LOGGER.debug("Grid is down; not writing plan to inverter")
        elif self._adapter_configured() and (
            self._get_value(CONF_AUTO_APPLY_RECOMMENDATIONS)
            or force_charge_active
            or self._force_charge_restore_pending
        ):
            if await self._apply_plan(plan):
                self._force_charge_restore_pending = False

        return state

    async def async_clear_history(self) -> None:
        """Clear in-memory history."""

        self._telemetry_history.clear()
        self._consumption_forecaster.invalidate_cache()
        self._pv_baseline.invalidate_cache()
        await self.async_request_refresh()

    def _get_value(self, key: str) -> Any:
        """Return the merged value from options or data."""

        return self.config_entry.options.get(key, self.config_entry.data.get(key))

    def _build_tariff_config(self) -> TariffConfig:
        """Resolve tariff config from entry data."""

        tariff_type = TariffType(self._get_value(CONF_TARIFF_TYPE) or TariffType.FLAT)
        return TariffConfig(
            tariff_type=tariff_type,
            flat_rate=self._safe_float(self._get_value(CONF_FLAT_RATE)),
            day_rate=self._safe_float(self._get_value(CONF_DAY_RATE)),
            night_rate=self._safe_float(self._get_value(CONF_NIGHT_RATE)),
            night_start=self._safe_time(self._get_value(CONF_NIGHT_START)),
            night_end=self._safe_time(self._get_value(CONF_NIGHT_END)),
        )

    def _build_battery_config(self) -> BatteryConfig:
        """Resolve battery configuration from entry data."""

        capacity = self._safe_float(self._get_value(CONF_BATTERY_CAPACITY_KWH))
        if capacity is None:
            raise UpdateFailed("Battery capacity is not configured")

        return BatteryConfig(
            capacity_kwh=capacity,
            min_soc_override=self._safe_int(self._get_value(CONF_MIN_SOC_OVERRIDE)),
            target_soc_override=self._safe_int(self._get_value(CONF_TARGET_SOC_OVERRIDE)),
        )

    def _build_balance_config(self) -> BalanceConfig:
        """Resolve balance configuration from entry data."""
        return BalanceConfig(
            trigger_threshold=self._safe_float(self._get_value(CONF_BALANCE_TRIGGER_THRESHOLD)) or DEFAULT_BALANCE_TRIGGER_THRESHOLD,
            stop_threshold=self._safe_float(self._get_value(CONF_BALANCE_STOP_THRESHOLD)) or DEFAULT_BALANCE_STOP_THRESHOLD,
            max_charge_w=self._safe_int(self._get_value(CONF_BALANCE_MAX_CHARGE_W)) or DEFAULT_BALANCE_MAX_CHARGE_W,
            target_soc=self._safe_int(self._get_value(CONF_BALANCE_TARGET_SOC)) or DEFAULT_BALANCE_TARGET_SOC,
            allow_grid=bool(self._get_value(CONF_BALANCE_ALLOW_GRID) if self._get_value(CONF_BALANCE_ALLOW_GRID) is not None else DEFAULT_BALANCE_ALLOW_GRID),
            max_runtime_h=self._safe_int(self._get_value(CONF_BALANCE_MAX_RUNTIME_H)) or DEFAULT_BALANCE_MAX_RUNTIME_H,
            cooldown_days=self._safe_int(self._get_value(CONF_BALANCE_COOLDOWN_DAYS)) or DEFAULT_BALANCE_COOLDOWN_DAYS,
            voltage_v=self._safe_float(self._get_value(CONF_BALANCE_VOLTAGE_V)) or DEFAULT_BALANCE_VOLTAGE_V,
        )

    async def request_balance(self) -> None:
        """Arm the balancing mode and trigger a refresh."""
        self._balance_requested = True
        _LOGGER.info("Battery balancing manually requested")
        await self.async_request_refresh()

    async def cancel_balance(self) -> None:
        """Cancel the active balancing request."""
        self._balance_requested = False
        _LOGGER.info("Battery balancing cancelled")
        await self.async_request_refresh()

    async def start_force_charge(self) -> None:
        """Start charging the battery from grid immediately."""
        self._force_charge_until = datetime.now(UTC) + timedelta(hours=FORCE_CHARGE_MAX_RUNTIME_H)
        _LOGGER.info(
            "Manual battery charge requested (to %d%%, max %d h)",
            FORCE_CHARGE_TARGET_SOC, FORCE_CHARGE_MAX_RUNTIME_H,
        )
        if not self._adapter_configured():
            _LOGGER.warning(
                "No inverter adapter configured; manual charge plan will not be written"
            )
        await self.async_refresh()

    async def stop_force_charge(self) -> None:
        """Stop a manual charge and restore the regular plan."""
        if self._force_charge_until is not None:
            self._force_charge_until = None
            self._force_charge_restore_pending = True
            _LOGGER.info("Manual battery charge stopped")
        await self.async_refresh()

    def _update_force_charge_state(self, soc: float | None) -> bool:
        """Return whether a manual charge is active, ending it on target SoC or timeout."""
        if self._force_charge_until is None:
            return False
        if soc is not None and soc >= FORCE_CHARGE_TARGET_SOC:
            _LOGGER.info("Manual battery charge complete: SoC %.0f%%", soc)
        elif datetime.now(UTC) >= self._force_charge_until:
            _LOGGER.info(
                "Manual battery charge stopped after %d h timeout", FORCE_CHARGE_MAX_RUNTIME_H
            )
        else:
            return True
        self._force_charge_until = None
        self._force_charge_restore_pending = True
        return False

    def _adapter_configured(self) -> bool:
        adapter = self._get_value(CONF_INVERTER_ADAPTER)
        return adapter not in (None, InverterAdapterType.NONE, "none")

    def _applied_plan_charging_now(self) -> bool:
        """Return True when the plan written to the inverter grid-charges right now."""
        if not (self._get_value(CONF_AUTO_APPLY_RECOMMENDATIONS) and self._adapter_configured()):
            return False
        plan = self.data.plan if self.data is not None else None
        if not plan or not plan.slots:
            return False
        now = dt_util.now()
        now_min = now.hour * 60 + now.minute
        slots = sorted(plan.slots, key=lambda s: s.start_time.hour * 60 + s.start_time.minute)
        active = slots[-1]
        for slot in slots:
            if slot.start_time.hour * 60 + slot.start_time.minute <= now_min:
                active = slot
        return active.charge_from_grid

    def _get_sun_times(self) -> SunTimes | None:
        """Fetch today's sunrise/sunset from the HA sun integration."""
        try:
            from homeassistant.helpers import sun as sun_helper  # noqa: PLC0415
            from datetime import timedelta  # noqa: PLC0415

            today_start = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
            rising = sun_helper.get_astral_event_next(self.hass, "sunrise", today_start)
            setting = sun_helper.get_astral_event_next(self.hass, "sunset", today_start)
            local = dt_util.DEFAULT_TIME_ZONE
            return SunTimes(
                sunrise=rising.astimezone(local).time().replace(second=0, microsecond=0),
                sunset=setting.astimezone(local).time().replace(second=0, microsecond=0),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sun times unavailable; strategies will use defaults")
            return None

    async def _async_fetch_outages(self, now: datetime) -> list[OutageWindow]:
        """Read outage events for the planning horizon from any calendar entity."""
        entity_id = self._get_value(CONF_OUTAGE_CALENDAR_ENTITY)
        if not entity_id:
            return []
        try:
            response = await self.hass.services.async_call(
                "calendar",
                "get_events",
                {
                    "entity_id": entity_id,
                    "start_date_time": now - timedelta(hours=OUTAGE_HORIZON_H),
                    "end_date_time": now + timedelta(hours=OUTAGE_HORIZON_H),
                },
                blocking=True,
                return_response=True,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Unable to read outage calendar %s", entity_id, exc_info=True)
            return []

        events = ((response or {}).get(entity_id) or {}).get("events") or []
        outages: list[OutageWindow] = []
        for event in events:
            start = self._parse_event_time(event.get("start"))
            end = self._parse_event_time(event.get("end"))
            # All-day events carry no time of day and are not outage windows.
            if start is None or end is None or end <= start:
                continue
            outages.append(OutageWindow(start=start, end=end, summary=event.get("summary")))
        return sorted(outages, key=lambda o: o.start)

    @staticmethod
    def _parse_event_time(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            parsed: datetime | None = value
        elif isinstance(value, str) and "T" in value:
            parsed = dt_util.parse_datetime(value)
        else:
            return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
        return dt_util.as_local(parsed)

    def _grid_available(self) -> bool | None:
        """Return grid presence from a binary sensor (on = grid) or a voltage sensor."""
        entity_id = self._get_value(CONF_GRID_STATUS_ENTITY)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in {"unknown", "unavailable"}:
            return None
        value = str(state.state).strip().lower()
        if value in {"on", "true", "connected", "on-grid", "on_grid", "grid"}:
            return True
        if value in {"off", "false", "disconnected", "off-grid", "off_grid"}:
            return False
        try:
            return float(value) >= GRID_VOLTAGE_MIN_V
        except ValueError:
            _LOGGER.debug("Unrecognised grid status %s=%s", entity_id, state.state)
            return None

    @staticmethod
    def _recommendation_from_plan(plan: Plan, ctx: DecisionContext) -> Recommendation:
        """Derive a backward-compatible Recommendation from the plan."""
        charges = any(s.charge_from_grid for s in plan.slots)
        first_slot = plan.slots[0] if plan.slots else None
        return Recommendation(
            charge_from_grid=charges,
            target_soc=first_slot.target_soc if first_slot else ctx.target_soc,
            min_soc=ctx.min_soc,
            expected_balance_kwh=plan.expected_balance_kwh,
            estimated_savings=plan.estimated_savings_uah,
            active_mode=ctx.mode,
            reason_codes=[s.reason for s in plan.slots[:1]],
            messages=list(plan.notes),
            bad_weather_risk=weather_risk(ctx.forecast),
            should_charge=charges,
            energy_deficit=plan.expected_balance_kwh is not None and plan.expected_balance_kwh < 0,
        )

    async def _apply_plan(self, plan: Plan) -> bool:
        """Write plan to inverter via the configured adapter (throttled to changes).

        Returns True when the plan is on the inverter (written now or unchanged).
        """
        from .adapters import get_adapter  # noqa: PLC0415

        plan_hash = hash(
            tuple((s.start_time, s.target_soc, s.charge_from_grid) for s in plan.slots)
        )
        if plan_hash == self._last_applied_plan_hash:
            return True

        adapter_type = self._get_value(CONF_INVERTER_ADAPTER) or InverterAdapterType.NONE
        prefix = self._get_value(CONF_SUNSYNK_ENTITY_PREFIX) or ""
        device_name = self._get_value(CONF_SOLARMAN_DEVICE_NAME) or "inverter"
        adapter = get_adapter(str(adapter_type), entity_prefix=str(prefix), device_name=str(device_name))

        try:
            await adapter.async_apply_plan(self.hass, plan)
            self._last_applied_plan_hash = plan_hash
            _LOGGER.debug("Plan applied via %s adapter", adapter.name)
            return True
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Failed to apply plan via %s adapter", adapter.name)
            return False

    def _estimate_consumption_forecast(self) -> tuple[float | None, float | None, float | None]:
        """Estimate daily home consumption (kWh) from telemetry history.

        Uses per-hour medians from ``_telemetry_history`` so short spikes
        don't dominate, and fills missing hours with the median of the known
        hours.  Samples flagged ``grid_charging`` are ignored.  Falls back to
        a conservative estimate when history is sparse.
        Returns ``(today_kwh, tomorrow_kwh, confidence)``.
        """

        valid = [
            s
            for s in self._telemetry_history
            if s.home_consumption_kw is not None
            and s.updated_at is not None
            and not s.grid_charging
        ]
        if not valid:
            return None, None, None

        hourly: dict[int, list[float]] = {}
        for snap in valid:
            h = snap.updated_at.hour
            if h not in hourly:
                hourly[h] = []
            hourly[h].append(snap.home_consumption_kw)  # type: ignore[arg-type]

        available_hours = len(hourly)

        if available_hours < 2:
            # Sparse: conservative estimate capped at 50 % confidence
            overall = statistics.median(
                s.home_consumption_kw for s in valid  # type: ignore[type-var]
            )
            daily_kwh = round(overall * 24 * 0.9, 3)
            confidence = round(available_hours / 24 * 0.5, 2)
            return daily_kwh, daily_kwh, confidence

        hourly_values = {h: statistics.median(v) for h, v in hourly.items()}
        fill = statistics.median(hourly_values.values())
        daily_kwh = round(
            sum(hourly_values.get(h, fill) for h in range(24)), 3
        )
        confidence = round(available_hours / 24, 2)
        return daily_kwh, daily_kwh, confidence

    def _estimate_forecast_confidence(self, forecast: ForecastSnapshot) -> float:
        """Estimate confidence from forecast completeness."""

        values = [forecast.today_kwh, forecast.tomorrow_kwh, forecast.remaining_today_kwh]
        available = sum(value is not None for value in values)
        return round(available / len(values), 2)

    def _is_forecast_degrading(self, forecast: ForecastSnapshot) -> bool:
        """Detect a basic degradation trend."""

        if forecast.today_kwh is None or forecast.tomorrow_kwh is None:
            return False
        return forecast.tomorrow_kwh < forecast.today_kwh * 0.75

    @staticmethod
    def _safe_time(value: Any) -> "time | None":
        """Parse a time value from config (string or datetime.time)."""
        from datetime import time as _time  # noqa: PLC0415
        if value in (None, ""):
            return None
        if isinstance(value, _time):
            return value
        try:
            return _time.fromisoformat(str(value))
        except (ValueError, AttributeError):
            return None

    @staticmethod
    def _safe_float(value: Any) -> float | None:
        """Convert an unknown value to float."""

        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_int(value: Any) -> int | None:
        """Convert an unknown value to int."""

        if value in (None, ""):
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None