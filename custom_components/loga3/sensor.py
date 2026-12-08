"""Sensors from LOGA: presence and working time today, remaining vacation, time account, payslips, tasks, ideas,
messages and fetch status. Entity ids are fixed (German, like the LOGA UI) so automations do not depend on the
language of Home Assistant."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import LogaConfigEntry
from .absences import on_day
from .entity import LogaEntity
from .worktime import summarize

STATES = ["idle", "ok", "login_failed", "error"]
PRESENCE = ["out", "work", "pause"]


async def async_setup_entry(
    hass: HomeAssistant, entry: LogaConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    async_add_entities([
        LogaStatusSensor(m), LogaPresenceSensor(m), LogaWorkedSensor(m), LogaVacationSensor(m), LogaBalanceSensor(m),
        LogaPayslipSensor(m), LogaTasksSensor(m), LogaIdeasSensor(m), LogaMessagesSensor(m),
    ])


class LogaStatusSensor(LogaEntity, SensorEntity):
    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, manager) -> None:
        super().__init__(manager, "status")
        self.entity_id = "sensor.loga_abruf"

    @property
    def native_value(self) -> str:
        return self.manager.status.state

    @property
    def extra_state_attributes(self) -> dict:
        s = self.manager.status
        iso = lambda v: v.isoformat() if v else None  # noqa: E731
        return {
            "letzter_abruf": iso(s.last_run),
            "letzter_erfolg": iso(s.last_success),
            "letzte_buchungen": iso(s.last_terminal),
            "naechster_abruf": iso(s.next_run),
            "meldung": s.message,
            "uebertragung": s.export_state,
            "uebertragung_zuletzt": iso(s.export_at),
            "uebertragung_meldung": s.export_message,
            "uebertragung_wartend": len(self.manager.queue.pending),
        }


class LogaPresenceSensor(LogaEntity, SensorEntity):
    """Presence according to today's bookings: out (not there/left), work, pause; today's absence as attribute."""

    _attr_translation_key = "presence"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PRESENCE
    _attr_icon = "mdi:badge-account"

    def __init__(self, manager) -> None:
        super().__init__(manager, "presence")
        self.entity_id = "sensor.loga_anwesenheit"

    @property
    def native_value(self) -> str:
        return summarize(self.manager.data.bookings, dt_util.now()).state

    @property
    def extra_state_attributes(self) -> dict:
        now = dt_util.now()
        s = summarize(self.manager.data.bookings, now)
        today = [b for b in self.manager.data.bookings if b.at.date() == now.date()]
        # Every kind, holidays and sick leave included (the calendar leaves those out by default), so a dashboard
        # can show "Feiertag" instead of "not there".
        data = self.manager.data
        absent = on_day(data.work_absences if data.work_absences_known else data.absences, now.date())
        return {
            "abwesenheit_heute": ", ".join(dict.fromkeys(a.kind for a in absent)) or None,
            "seit": s.since.isoformat() if s.since else None,
            "letzte_buchung": s.last.text if s.last else None,
            "buchungen": [f"{b.at:%H:%M} {b.text}{' (beantragt)' if b.request else ''}" for b in today],
        }


class LogaWorkedSensor(LogaEntity, SensorEntity):
    """Booked working time today (without breaks, current section up to now; LOGA itself may differ)."""

    _attr_translation_key = "worked_today"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:briefcase-clock"

    def __init__(self, manager) -> None:
        super().__init__(manager, "worked_today")
        self.entity_id = "sensor.loga_arbeitszeit_heute"

    @property
    def native_value(self) -> float:
        worked = summarize(self.manager.data.bookings, dt_util.now()).worked
        return round(worked.total_seconds() / 3600, 3)


class LogaVacationSensor(LogaEntity, SensorEntity):
    _attr_translation_key = "vacation_left"
    _attr_native_unit_of_measurement = "d"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:beach"

    def __init__(self, manager) -> None:
        super().__init__(manager, "vacation_left")
        self.entity_id = "sensor.loga_resturlaub"

    @property
    def native_value(self) -> float | None:
        return self.manager.data.vacation_left


class LogaBalanceSensor(LogaEntity, SensorEntity):
    """Time account in decimal hours, as LOGA shows it ("102,14" = 102.14 h, not hours,minutes)."""

    _attr_translation_key = "balance"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:scale-balance"

    def __init__(self, manager) -> None:
        super().__init__(manager, "balance")
        self.entity_id = "sensor.loga_zeitkonto"

    @property
    def native_value(self) -> float | None:
        return self.manager.data.balance[1]

    @property
    def extra_state_attributes(self) -> dict:
        return {"bezeichnung": self.manager.data.balance[0], "konten": self.manager.data.accounts}


class LogaPayslipSensor(LogaEntity, SensorEntity):
    """Date of the newest document in the personal documents (payslips). The PDFs themselves are not downloaded."""

    _attr_translation_key = "payslip"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:file-document-outline"

    def __init__(self, manager) -> None:
        super().__init__(manager, "payslip")
        self.entity_id = "sensor.loga_letzte_abrechnung"

    @property
    def native_value(self):
        docs = self.manager.data.documents
        return docs[0].created if docs else None

    @property
    def extra_state_attributes(self) -> dict:
        docs = self.manager.data.documents
        return {
            "neu": sum(1 for d in docs if d.new),
            "dokumente": [f"{d.created:%d.%m.%Y} {d.name}{' (neu)' if d.new else ''}" if d.created else d.name for d in docs],
        }


class _CountSensor(LogaEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _field = ""

    @property
    def native_value(self) -> int | None:
        return getattr(self.manager.data, self._field)


class LogaTasksSensor(_CountSensor):
    _attr_translation_key = "tasks"
    _attr_icon = "mdi:clipboard-check-outline"
    _field = "tasks"

    def __init__(self, manager) -> None:
        super().__init__(manager, "tasks")
        self.entity_id = "sensor.loga_offene_aufgaben"


class LogaIdeasSensor(_CountSensor):
    _attr_translation_key = "ideas"
    _attr_icon = "mdi:lightbulb-outline"
    _field = "ideas"

    def __init__(self, manager) -> None:
        super().__init__(manager, "ideas")
        self.entity_id = "sensor.loga_ungelesene_ideen"


class LogaMessagesSensor(LogaEntity, SensorEntity):
    """Messages on the LOGA start page (welcome and application text): count, texts as attribute."""

    _attr_translation_key = "messages"
    _attr_icon = "mdi:message-text-outline"

    def __init__(self, manager) -> None:
        super().__init__(manager, "messages")
        self.entity_id = "sensor.loga_mitteilungen"

    @property
    def native_value(self) -> int:
        return len(self.manager.data.messages)

    @property
    def extra_state_attributes(self) -> dict:
        return {"texte": self.manager.data.messages}
