"""Tests for integration setup."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.smart_energy_manager.const import (
    CONF_NIGHT_CHARGE_POLICY,
    NightChargePolicy,
)


async def test_setup_entry_creates_entities(hass: HomeAssistant, setup_integration) -> None:
    """Ensure the config entry sets up the core entities."""

    assert hass.states.get("sensor.smart_energy_manager_target_soc") is not None
    assert hass.states.get("binary_sensor.smart_energy_manager_should_charge") is not None
    assert hass.states.get("switch.smart_energy_manager_eco_mode") is not None
    assert hass.states.get("number.smart_energy_manager_target_soc_override") is not None
    assert hass.states.get("switch.smart_energy_manager_balancing_mode") is not None or hass.states.get("switch.smart_energy_manager_battery_balancing_mode") is not None
    assert hass.states.get("button.smart_energy_manager_start_balance") is not None or hass.states.get("button.smart_energy_manager_start_battery_balancing") is not None
    assert hass.states.get("button.smart_energy_manager_cancel_balance") is not None or hass.states.get("button.smart_energy_manager_cancel_battery_balancing") is not None
    assert hass.states.get("sensor.smart_energy_manager_balancing_status") is not None

async def test_night_charge_policy_select(hass: HomeAssistant, setup_integration) -> None:
    """The policy select defaults to forecast and selecting an option persists it."""

    entity_id = "select.smart_energy_manager_night_charge_policy"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == NightChargePolicy.FORECAST
    assert set(state.attributes["options"]) == {p.value for p in NightChargePolicy}

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": NightChargePolicy.SKIP_IF_PV_COVERS},
        blocking=True,
    )
    await hass.async_block_till_done()

    policy = setup_integration.options[CONF_NIGHT_CHARGE_POLICY]
    assert policy == NightChargePolicy.SKIP_IF_PV_COVERS
    assert hass.states.get(entity_id).state == NightChargePolicy.SKIP_IF_PV_COVERS
