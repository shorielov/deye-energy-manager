"""Constants for the Smart Energy Manager integration."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum

DOMAIN = "smart_energy_manager"
PLATFORMS: list[str] = ["sensor", "binary_sensor", "switch", "number"]

CONF_BATTERY_SOC_ENTITY = "battery_soc_entity"
CONF_BATTERY_POWER_ENTITY = "battery_power_entity"
CONF_BATTERY_CAPACITY_KWH = "battery_capacity_kwh"
CONF_BATTERY_TEMPERATURE_ENTITY = "battery_temperature_entity"

CONF_PV_POWER_ENTITY = "pv_power_entity"
CONF_PV_GENERATION_TODAY_ENTITY = "pv_generation_today_entity"

CONF_GRID_IMPORT_ENTITY = "grid_import_entity"
CONF_GRID_EXPORT_ENTITY = "grid_export_entity"

CONF_HOME_CONSUMPTION_ENTITY = "home_consumption_entity"
CONF_TODAY_LOAD_CONSUMPTION_ENTITY = "today_load_consumption_entity"
CONF_SMART_LOAD_TODAY_ENTITY = "smart_load_today_entity"

CONF_FORECAST_TODAY_ENTITY = "forecast_today_entity"
CONF_FORECAST_TOMORROW_ENTITY = "forecast_tomorrow_entity"
CONF_FORECAST_REMAINING_ENTITY = "forecast_remaining_entity"
CONF_FORECAST_PEAK_TODAY_ENTITY = "forecast_peak_today_entity"
CONF_FORECAST_PEAK_TOMORROW_ENTITY = "forecast_peak_tomorrow_entity"
CONF_PV_PEAK_KW = "pv_peak_kw"

CONF_FLAT_RATE = "flat_rate"
CONF_DAY_RATE = "day_rate"
CONF_NIGHT_RATE = "night_rate"
CONF_NIGHT_START = "night_start"
CONF_NIGHT_END = "night_end"
CONF_TARIFF_TYPE = "tariff_type"

CONF_MODE = "mode"
CONF_AUTO_APPLY_RECOMMENDATIONS = "auto_apply_recommendations"
CONF_MIN_SOC_OVERRIDE = "min_soc_override"
CONF_TARGET_SOC_OVERRIDE = "target_soc_override"
CONF_SCAN_INTERVAL_SECONDS = "scan_interval_seconds"
CONF_INVERTER_ADAPTER = "inverter_adapter"
CONF_SUNSYNK_ENTITY_PREFIX = "sunsynk_entity_prefix"
CONF_SOLARMAN_DEVICE_NAME = "solarman_device_name"

DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)
DEFAULT_MIN_SOC = 20
DEFAULT_TARGET_SOC = 80
DEFAULT_BATTERY_TEMPERATURE_C = 20.0
DEFAULT_TARIFF_TYPE = "flat"
DEFAULT_SCAN_INTERVAL_SECONDS = 60
DEFAULT_BAD_WEATHER_THRESHOLD = 0.5

ATTR_ESTIMATED_SAVINGS = "estimated_savings"
ATTR_REASON_CODES = "reason_codes"
ATTR_FORECAST_CONFIDENCE = "forecast_confidence"
ATTR_EXPECTED_BALANCE = "expected_balance"
ATTR_ACTIVE_MODE = "active_mode"
ATTR_CONSUMPTION_TODAY_KWH = "consumption_today_kwh"
ATTR_CONSUMPTION_TOMORROW_KWH = "consumption_tomorrow_kwh"
ATTR_CONSUMPTION_CONFIDENCE = "consumption_confidence"
ATTR_CONSUMPTION_SOURCE = "consumption_source"
ATTR_TODAY_LOAD_KWH = "today_load_kwh"
ATTR_SMART_LOAD_TODAY_KWH = "smart_load_today_kwh"

SERVICE_RECOMPUTE = "recompute"
SERVICE_CLEAR_HISTORY = "clear_history"
SERVICE_SET_MODE = "set_mode"

CONF_BALANCE_IMBALANCE_ENTITY = "balance_imbalance_entity"
CONF_BALANCE_TRIGGER_THRESHOLD = "balance_trigger_threshold"
CONF_BALANCE_STOP_THRESHOLD = "balance_stop_threshold"
CONF_BALANCE_MAX_CHARGE_W = "balance_max_charge_w"
CONF_BALANCE_TARGET_SOC = "balance_target_soc"
CONF_BALANCE_ALLOW_GRID = "balance_allow_grid"
CONF_BALANCE_MAX_RUNTIME_H = "balance_max_runtime_h"
CONF_BALANCE_COOLDOWN_DAYS = "balance_cooldown_days"
CONF_BALANCE_VOLTAGE_V = "balance_voltage_v"

DEFAULT_BALANCE_TRIGGER_THRESHOLD = 0.05
DEFAULT_BALANCE_STOP_THRESHOLD = 0.02
DEFAULT_BALANCE_MAX_CHARGE_W = 2000
DEFAULT_BALANCE_TARGET_SOC = 100
DEFAULT_BALANCE_ALLOW_GRID = True
DEFAULT_BALANCE_MAX_RUNTIME_H = 6
DEFAULT_BALANCE_COOLDOWN_DAYS = 14
DEFAULT_BALANCE_VOLTAGE_V = 51.2

FORCE_CHARGE_TARGET_SOC = 100
FORCE_CHARGE_MAX_RUNTIME_H = 6

CONF_OUTAGE_CALENDAR_ENTITY = "outage_calendar_entity"
CONF_GRID_STATUS_ENTITY = "grid_status_entity"
CONF_OUTAGE_RESERVE_SOC = "outage_reserve_soc"

DEFAULT_OUTAGE_RESERVE_SOC = 0
OUTAGE_HORIZON_H = 24
OUTAGE_PRECHARGE_H = 2
# Outages separated by less than this are treated as one window.
OUTAGE_MERGE_GAP_MIN = 30
# Margin for inverter losses and above-average load during the outage.
OUTAGE_ENERGY_MARGIN = 1.15
DEFAULT_OUTAGE_LOAD_KW = 0.5
# A grid voltage sensor below this value means the grid is down.
GRID_VOLTAGE_MIN_V = 100.0

CONF_NIGHT_CHARGE_POLICY = "night_charge_policy"
CONF_NIGHT_RESERVE_SOC = "night_reserve_soc"
# PV is assumed to cover the household load this many hours after sunrise.
PV_RAMP_HOURS = 2.0
NIGHT_CHARGE_MARGIN = 1.1
# skip_if_pv_covers: risk-adjusted PV must exceed consumption by this factor.
PV_COVER_FACTOR = 1.2


class EnergyMode(StrEnum):
    """Supported strategy modes."""

    ECO = "eco"
    WINTER = "winter"
    AUTONOMOUS = "autonomous"
    BACKUP = "backup"
    BALANCED = "balanced"
    BALANCING = "balancing"


class TariffType(StrEnum):
    """Supported tariff types."""

    FLAT = "flat"
    DUAL = "dual"


class NightChargePolicy(StrEnum):
    """How the balanced strategy sizes the cheap-window grid charge."""

    FORECAST = "forecast"
    SKIP_IF_PV_COVERS = "skip_if_pv_covers"
    FIXED_RESERVE = "fixed_reserve"


class ConsumptionSource(StrEnum):
    """Which data path produced the consumption forecast."""

    STATISTICS = "statistics"
    POWER_HISTORY = "power_history"
    FALLBACK = "fallback"
    NONE = "none"


class InverterAdapterType(StrEnum):
    """Supported inverter adapter integrations."""

    NONE = "none"
    SUNSYNK = "sunsynk"
    SOLARMAN = "solarman"


class RecommendationCode(StrEnum):
    """Decision rationale codes."""

    LOW_FORECAST = "low_forecast"
    HIGH_CONSUMPTION = "high_consumption"
    CHEAP_TARIFF = "cheap_tariff"
    WINTER_GUARD = "winter_guard"
    BATTERY_PROTECTION = "battery_protection"
    MISSING_DATA = "missing_data"
    PV_PRIORITY = "pv_priority"
    NO_GRID_CHARGE = "no_grid_charge"
    BACKUP_MODE = "backup_mode"
    INSUFFICIENT_DEFICIT = "insufficient_deficit"
    BALANCING_ACTIVE = "balancing_active"
    BALANCING_POSTPONED_PV = "balancing_postponed_pv"
    BALANCING_SCHEDULED_NIGHT = "balancing_scheduled_night"
    BALANCING_IDLE = "balancing_idle"
    BALANCING_COOLDOWN = "balancing_cooldown"
    FORCE_CHARGE = "force_charge"
    OUTAGE_PRECHARGE = "outage_precharge"
    OUTAGE_EXPECTED = "outage_expected"