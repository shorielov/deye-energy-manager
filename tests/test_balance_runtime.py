"""Tests for balancing runtime in the coordinator."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from homeassistant.core import HomeAssistant

from custom_components.smart_energy_manager.const import CONF_MODE, DOMAIN, EnergyMode
from custom_components.smart_energy_manager.coordinator import SmartEnergyCoordinator


async def test_request_balance_sets_flag(
    hass: HomeAssistant, setup_integration
) -> None:
    """request_balance() should set _balance_requested and trigger a refresh."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    assert coordinator._balance_requested is False
    await coordinator.request_balance()
    assert coordinator._balance_requested is True


async def test_cancel_balance_clears_flag(
    hass: HomeAssistant, setup_integration
) -> None:
    """cancel_balance() should clear the flag."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    coordinator._balance_requested = True
    await coordinator.cancel_balance()
    assert coordinator._balance_requested is False


async def test_balancing_mode_plan_strategy(
    hass: HomeAssistant, setup_integration
) -> None:
    """When mode=BALANCING and imbalance is above trigger, plan strategy should be 'balancing'."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    # Switch mode to BALANCING
    hass.config_entries.async_update_entry(
        coordinator.config_entry,
        options={**coordinator.config_entry.options, CONF_MODE: EnergyMode.BALANCING},
    )
    # Provide imbalance above default trigger (0.05)
    hass.states.async_set("sensor.battery_imbalance", "0.10")
    # Override config to point at the imbalance sensor
    hass.config_entries.async_update_entry(
        coordinator.config_entry,
        options={
            **coordinator.config_entry.options,
            CONF_MODE: EnergyMode.BALANCING,
            "balance_imbalance_entity": "sensor.battery_imbalance",
            "balance_trigger_threshold": 0.05,
        },
    )
    await hass.async_block_till_done()
    # Options updates reload the entry, which replaces the coordinator
    coordinator = hass.data[DOMAIN][setup_integration.entry_id]

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    plan = coordinator.data.plan
    assert plan is not None
    assert plan.strategy == "balancing"


async def test_stop_condition_clears_requested_flag(
    hass: HomeAssistant, setup_integration
) -> None:
    """When imbalance drops below stop_threshold, _balance_requested should clear."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    # Arm manually and set mode
    hass.config_entries.async_update_entry(
        coordinator.config_entry,
        options={
            **coordinator.config_entry.options,
            CONF_MODE: EnergyMode.BALANCING,
            "balance_imbalance_entity": "sensor.battery_imbalance",
            "balance_trigger_threshold": 0.05,
            "balance_stop_threshold": 0.02,
        },
    )
    await hass.async_block_till_done()
    # Options updates reload the entry, which replaces the coordinator
    coordinator = hass.data[DOMAIN][setup_integration.entry_id]
    coordinator._balance_requested = True
    # Imbalance below stop threshold
    hass.states.async_set("sensor.battery_imbalance", "0.01")

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator._balance_requested is False
    assert coordinator._balance_last_run is not None


async def test_balance_state_exposed_on_energy_state(
    hass: HomeAssistant, setup_integration
) -> None:
    """balance_requested and balance_imbalance should appear on EnergyState."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    state = coordinator.data
    assert hasattr(state, "balance_requested")
    assert hasattr(state, "balance_imbalance")
    assert hasattr(state, "balance_last_run")


async def test_force_charge_plan_and_restore(
    hass: HomeAssistant, setup_integration
) -> None:
    """Manual charge should grid-charge to 100%, be applied without auto-apply, then restore."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]
    get_value = coordinator._get_value
    coordinator._get_value = lambda key: (
        False if key == "auto_apply_recommendations" else get_value(key)
    )
    coordinator._adapter_configured = lambda: True
    coordinator._apply_plan = AsyncMock(return_value=True)

    await coordinator.start_force_charge()
    await hass.async_block_till_done()

    plan = coordinator.data.plan
    assert plan.strategy == "force_charge"
    assert all(s.charge_from_grid and s.target_soc == 100 for s in plan.slots)
    assert coordinator.data.force_charge_active is True
    assert coordinator.data.telemetry.grid_charging is True
    coordinator._apply_plan.assert_awaited()

    coordinator._apply_plan.reset_mock()
    await coordinator.stop_force_charge()
    await hass.async_block_till_done()

    assert coordinator.data.force_charge_active is False
    assert coordinator.data.plan.strategy != "force_charge"
    coordinator._apply_plan.assert_awaited_once()
    assert coordinator._force_charge_restore_pending is False


async def test_force_charge_ends_at_full_soc(
    hass: HomeAssistant, setup_integration
) -> None:
    """Manual charge should end automatically once SoC reaches 100%."""
    coordinator: SmartEnergyCoordinator = hass.data[DOMAIN][setup_integration.entry_id]

    await coordinator.start_force_charge()
    await hass.async_block_till_done()
    assert coordinator.data.force_charge_active is True

    hass.states.async_set("sensor.battery_soc", "100")
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.data.force_charge_active is False
    assert coordinator._force_charge_until is None
