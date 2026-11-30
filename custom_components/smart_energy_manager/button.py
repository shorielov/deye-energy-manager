"""Button platform for Smart Energy Manager."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SmartEnergyEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Smart Energy buttons."""

    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            SmartEnergyBalanceButton(coordinator),
            SmartEnergyBalanceCancelButton(coordinator),
            SmartEnergyForceChargeButton(coordinator),
            SmartEnergyForceChargeStopButton(coordinator),
        ]
    )


class SmartEnergyBalanceButton(SmartEnergyEntity, ButtonEntity):
    """Button that requests a battery balancing run."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "start_balance", "Start Battery Balancing")

    async def async_press(self) -> None:
        """Handle button press — arm balancing and refresh."""
        await self.coordinator.request_balance()


class SmartEnergyBalanceCancelButton(SmartEnergyEntity, ButtonEntity):
    """Button that cancels an active battery balancing request."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "cancel_balance", "Cancel Battery Balancing")

    async def async_press(self) -> None:
        """Handle button press — disarm balancing and refresh."""
        await self.coordinator.cancel_balance()


class SmartEnergyForceChargeButton(SmartEnergyEntity, ButtonEntity):
    """Button that starts charging the battery from grid immediately."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "force_charge", "Charge Battery Now")

    async def async_press(self) -> None:
        """Handle button press — start a manual grid charge."""
        await self.coordinator.start_force_charge()


class SmartEnergyForceChargeStopButton(SmartEnergyEntity, ButtonEntity):
    """Button that stops a manual charge and restores the regular plan."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "stop_force_charge", "Stop Battery Charging")

    async def async_press(self) -> None:
        """Handle button press — stop the manual grid charge."""
        await self.coordinator.stop_force_charge()
