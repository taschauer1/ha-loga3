"""LOGA3: absences, remaining vacation and time account from P&I LOGA3 (employee self-service portal).

Provides calendar.loga (one all-day event per absence; public holidays and sick leave only if enabled in the options),
sensors for presence, working time, remaining vacation, time account and the fetch status, and a button to fetch now.
Read-only. Credentials are stored only in the config entry.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import SIGNAL_UPDATED
from .manager import LogaManager

PLATFORMS = [Platform.CALENDAR, Platform.SENSOR, Platform.BUTTON]

type LogaConfigEntry = ConfigEntry[LogaManager]


async def async_setup_entry(hass: HomeAssistant, entry: LogaConfigEntry) -> bool:
    manager = LogaManager(hass, entry)
    await manager.async_load()
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    manager.async_start()
    entry.async_on_unload(manager.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: LogaConfigEntry) -> None:
    """Options take effect without a reload: the calendar filter is applied on read, the export on the next fetch."""
    async_dispatcher_send(hass, SIGNAL_UPDATED)


async def async_unload_entry(hass: HomeAssistant, entry: LogaConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
