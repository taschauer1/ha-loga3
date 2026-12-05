"""Calendar calendar.loga: one all-day event per absence (end exclusive), title = kind from LOGA."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import LogaConfigEntry
from .absences import Absence
from .const import UID_HOST
from .entity import LogaEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: LogaConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LogaCalendar(entry.runtime_data)])


def description_of(absence: Absence) -> str:
    lines = list(absence.details)
    if absence.days is not None:
        lines.append(f"Urlaubstage: {absence.days:g}".replace(".", ","))
    return "\n".join(lines)


def to_event(absence: Absence) -> CalendarEvent:
    slug = re.sub(r"[^a-z0-9]+", "-", absence.kind.casefold()).strip("-") or "abwesenheit"
    return CalendarEvent(
        start=absence.start,
        end=absence.last + timedelta(days=1),
        summary=absence.kind,
        description=description_of(absence) or None,
        uid=f"{slug}-{absence.start.isoformat()}-{absence.last.isoformat()}@{UID_HOST}",
    )


class LogaCalendar(LogaEntity, CalendarEntity):
    _attr_translation_key = "absences"

    def __init__(self, manager) -> None:
        super().__init__(manager, "calendar")
        self.entity_id = "calendar.loga"

    @property
    def event(self) -> CalendarEvent | None:
        """Current or next absence."""
        today = dt_util.now().date()
        return next((to_event(a) for a in self.manager.absences if a.last >= today), None)

    async def async_get_events(self, hass: HomeAssistant, start_date: datetime, end_date: datetime) -> list[CalendarEvent]:
        first, last = dt_util.as_local(start_date).date(), dt_util.as_local(end_date).date()
        return [to_event(a) for a in self.manager.absences if a.last >= first and a.start <= last]
