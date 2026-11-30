"""Tests for outage-calendar and grid-status handling in the coordinator."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.util import dt as dt_util

from custom_components.smart_energy_manager.const import (
    CONF_GRID_STATUS_ENTITY,
    CONF_OUTAGE_CALENDAR_ENTITY,
    DOMAIN,
    RecommendationCode,
)
from custom_components.smart_energy_manager.coordinator import SmartEnergyCoordinator


async def _reconfigure(hass: HomeAssistant, entry, **options) -> SmartEnergyCoordinator:
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


def _register_calendar(hass: HomeAssistant, events: list[dict]) -> list[ServiceCall]:
    calls: list[ServiceCall] = []

    async def _get_events(call: ServiceCall) -> dict:
        calls.append(call)
        return {call.data["entity_id"]: {"events": events}}

    hass.services.async_register(
        "calendar", "get_events", _get_events, supports_response=SupportsResponse.ONLY
    )
    return calls


async def test_calendar_outage_drives_plan(hass: HomeAssistant, setup_integration) -> None:
    start = dt_util.now().replace(second=0, microsecond=0) + timedelta(hours=3)
    end = start + timedelta(hours=4)
    calls = _register_calendar(
        hass,
        [
            {"start": start.isoformat(), "end": end.isoformat(), "summary": "Відключення"},
            # All-day events are not outage windows.
            {"start": start.date().isoformat(), "end": end.date().isoformat(), "summary": "Day"},
        ],
    )

    coordinator = await _reconfigure(
        hass, setup_integration, **{CONF_OUTAGE_CALENDAR_ENTITY: "calendar.outages"}
    )
    await coordinator.async_refresh()

    assert calls and calls[-1].data["entity_id"] == "calendar.outages"
    state = coordinator.data
    assert len(state.outages) == 1
    assert state.outages[0].start == start and state.outages[0].summary == "Відключення"
    assert state.next_outage_required_soc is not None
    assert any(s.reason == RecommendationCode.OUTAGE_PRECHARGE for s in state.plan.slots)
    assert any(s.reason == RecommendationCode.OUTAGE_EXPECTED for s in state.plan.slots)


async def test_missing_calendar_service_is_ignored(hass: HomeAssistant, setup_integration) -> None:
    coordinator = await _reconfigure(
        hass, setup_integration, **{CONF_OUTAGE_CALENDAR_ENTITY: "calendar.missing"}
    )
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data.outages == []


async def test_grid_down_pauses_inverter_writes(hass: HomeAssistant, setup_integration) -> None:
    hass.states.async_set("binary_sensor.grid", "off")
    coordinator = await _reconfigure(
        hass,
        setup_integration,
        **{CONF_GRID_STATUS_ENTITY: "binary_sensor.grid", "auto_apply_recommendations": True},
    )
    coordinator._adapter_configured = lambda: True
    coordinator._apply_plan = AsyncMock(return_value=True)

    await coordinator.async_refresh()
    assert coordinator.data.grid_available is False
    coordinator._apply_plan.assert_not_awaited()

    hass.states.async_set("binary_sensor.grid", "on")
    await coordinator.async_refresh()
    assert coordinator.data.grid_available is True
    coordinator._apply_plan.assert_awaited_once()


async def test_grid_voltage_sensor(hass: HomeAssistant, setup_integration) -> None:
    hass.states.async_set("sensor.grid_voltage", "0.0")
    coordinator = await _reconfigure(
        hass, setup_integration, **{CONF_GRID_STATUS_ENTITY: "sensor.grid_voltage"}
    )
    await coordinator.async_refresh()
    assert coordinator.data.grid_available is False

    hass.states.async_set("sensor.grid_voltage", "229.5")
    await coordinator.async_refresh()
    assert coordinator.data.grid_available is True
