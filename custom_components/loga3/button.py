"""Button button.loga_jetzt_abrufen: fetch LOGA now."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LogaConfigEntry
from .const import DOMAIN
from .entity import LogaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: LogaConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LogaFetchButton(entry.runtime_data)])


class LogaFetchButton(LogaEntity, ButtonEntity):
    _attr_translation_key = "fetch"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, manager) -> None:
        super().__init__(manager, "fetch")
        self.entity_id = "button.loga_jetzt_abrufen"

    async def async_press(self) -> None:
        if not await self.manager.async_run_now():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="fetch_not_possible")
