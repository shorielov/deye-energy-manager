"""Select platform for Smart Energy Manager."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_NIGHT_CHARGE_POLICY, DOMAIN, NightChargePolicy
from .entity import SmartEnergyEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Smart Energy selects."""

    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SmartEnergyNightPolicySelect(coordinator)])


class SmartEnergyNightPolicySelect(SmartEnergyEntity, SelectEntity):
    """Choose how the cheap-window grid charge is sized."""

    _attr_options = [p.value for p in NightChargePolicy]

    def __init__(self, coordinator) -> None:
        """Initialize the select."""

        super().__init__(coordinator, "night_charge_policy", "Night Charge Policy")

    @property
    def current_option(self) -> str:
        """Return the active policy."""

        entry = self.coordinator.config_entry
        value = entry.options.get(
            CONF_NIGHT_CHARGE_POLICY, entry.data.get(CONF_NIGHT_CHARGE_POLICY)
        )
        return value if value in self._attr_options else NightChargePolicy.FORECAST.value

    async def async_select_option(self, option: str) -> None:
        """Persist the chosen policy."""

        self.hass.config_entries.async_update_entry(
            self.coordinator.config_entry,
            options={**self.coordinator.config_entry.options, CONF_NIGHT_CHARGE_POLICY: option},
        )
        await self.coordinator.async_request_refresh()
