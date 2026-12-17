"""Fetching, storage and schedule (one instance per config entry).

Schedule (Home Assistant's time zone, 06:00-22:00, otherwise paused until 06:02): every 5 minutes (:02, :07, …)
today's bookings (presence, working time). If the last full fetch is older than 55 minutes, additionally everything
else: absences month by month from the previous month to 12 months ahead, remaining vacation, time account, payslip
list, tasks, ideas, messages. Afterwards the day's state goes to the export target (export.py) if address and token
are set in the options - also if LOGA is not answering right now (then from the queue). The LOGA session stays open;
expired -> log in again once. If a full fetch fails, the whole previous state stays - automations that mirror the
calendar never delete events just because LOGA is not answering. A rejected login is never retried (account lock) but
leads to "Re-authenticate".
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import absences, export, loga, worktime
from .const import (
    CONF_HOME_TOKEN,
    CONF_HOME_URL,
    CONF_INCLUDE_HOLIDAYS,
    CONF_INCLUDE_SICK_LEAVE,
    MONTHS_AHEAD,
    SIGNAL_UPDATED,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)
START_DELAY = timedelta(minutes=1)
MANUAL_COOLDOWN = timedelta(minutes=2)
FULL_EVERY = timedelta(minutes=55)
FIRST_HOUR, LAST_HOUR, STEP, OFFSET = 6, 22, 5, 2


@dataclass
class Status:
    """state: idle, ok, login_failed, error."""

    state: str = "idle"
    last_run: datetime | None = None
    last_success: datetime | None = None  # last full fetch
    last_terminal: datetime | None = None  # last fetch of the bookings
    next_run: datetime | None = None
    message: str | None = None
    export_state: str = "off"  # off, ok, error (export.Result)
    export_at: datetime | None = None  # last time everything was accepted
    export_message: str | None = None


@dataclass
class Data:
    absences: list[absences.Absence] = field(default_factory=list)  # default calendar selection
    work_absences: list[absences.Absence] = field(default_factory=list)  # every kind
    # Only known after a full fetch with version 1.1 or later - before that (storage of 1.0) the list is empty and must
    # not be exported or used for the calendar, otherwise the receiver would delete the absences in the window.
    work_absences_known: bool = False
    vacation_left: float | None = None
    accounts: dict[str, float | None] = field(default_factory=dict)
    bookings: list[worktime.Booking] = field(default_factory=list)
    documents: list[worktime.Document] = field(default_factory=list)
    tasks: int | None = None
    ideas: int | None = None
    messages: list[str] = field(default_factory=list)

    @property
    def balance(self) -> tuple[str | None, float | None]:
        """Time account: "Saldo …" (otherwise the first entry)."""
        key = next((k for k in self.accounts if "saldo" in k.casefold()), next(iter(self.accounts), None))
        return key, self.accounts.get(key) if key else None

    def to_store(self) -> dict:
        return {
            "absences": [a.to_store() for a in self.absences],
            "work_absences": [a.to_store() for a in self.work_absences],
            "work_absences_known": self.work_absences_known,
            "vacation_left": self.vacation_left,
            "accounts": self.accounts,
            "bookings": [b.to_store() for b in self.bookings],
            "documents": [d.to_store() for d in self.documents],
            "tasks": self.tasks,
            "ideas": self.ideas,
            "messages": self.messages,
        }

    @classmethod
    def from_store(cls, d: dict) -> Data:
        accounts = d.get("accounts")
        if accounts is None and d.get("balance_label"):  # storage of the first version
            accounts = {d["balance_label"]: d.get("balance")}
        return cls(
            absences=[absences.Absence.from_store(a) for a in d.get("absences", [])],
            work_absences=[absences.Absence.from_store(a) for a in d.get("work_absences", [])],
            work_absences_known=bool(d.get("work_absences_known")),
            vacation_left=d.get("vacation_left"),
            accounts=accounts or {},
            bookings=[worktime.Booking.from_store(b) for b in d.get("bookings", [])],
            documents=[worktime.Document.from_store(x) for x in d.get("documents", [])],
            tasks=d.get("tasks"),
            ideas=d.get("ideas"),
            messages=list(d.get("messages") or []),
        )

    def calendar_absences(self, holidays: bool, sick_leave: bool) -> list[absences.Absence]:
        """Absences for the calendar. Without the list of all kinds (storage of 1.0) only the default selection."""
        if not self.work_absences_known:
            return self.absences
        return absences.select(self.work_absences, holidays, sick_leave)


def month_windows(today: date, months_ahead: int = MONTHS_AHEAD) -> list[tuple[date, date]]:
    """(first, last day) per month, from the previous month to months_ahead months after the current one."""
    first = date(today.year, today.month, 1)
    first = date(first.year - 1, 12, 1) if first.month == 1 else date(first.year, first.month - 1, 1)
    result = []
    for _ in range(months_ahead + 2):
        nxt = date(first.year + 1, 1, 1) if first.month == 12 else date(first.year, first.month + 1, 1)
        result.append((first, nxt - timedelta(days=1)))
        first = nxt
    return result


def next_run(now: datetime, tz: tzinfo | None = None) -> datetime:
    """Next tick: every 5 minutes (:02, :07, …) from 06:02 to 22:02 local time (default: Home Assistant's zone)."""
    tz = tz or dt_util.get_default_time_zone()
    local = now.astimezone(tz).replace(second=0, microsecond=0)
    minute = (local.minute - OFFSET) // STEP * STEP + OFFSET + STEP
    candidate = local.replace(minute=0) + timedelta(minutes=minute)
    if candidate.hour < FIRST_HOUR:
        candidate = datetime.combine(candidate.date(), time(FIRST_HOUR, OFFSET), tz)
    elif candidate.hour > LAST_HOUR or (candidate.hour == LAST_HOUR and candidate.minute > OFFSET):
        candidate = datetime.combine(candidate.date() + timedelta(days=1), time(FIRST_HOUR, OFFSET), tz)
    return dt_util.as_utc(candidate)


class LogaManager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store: Store[dict] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}")
        self.data = Data()
        self.status = Status()
        self.rpc_cache: dict = {}
        self._client: loga.LogaClient | None = None
        self._unsub: CALLBACK_TYPE | None = None
        self._lock = asyncio.Lock()
        self._stopped = False
        self.queue = export.Queue()

    @property
    def absences(self) -> list[absences.Absence]:
        """Absences shown in the calendar, filtered by the options (read on every access, no reload needed)."""
        options = self.entry.options
        return self.data.calendar_absences(
            bool(options.get(CONF_INCLUDE_HOLIDAYS, False)), bool(options.get(CONF_INCLUDE_SICK_LEAVE, False))
        )

    # --- storage ---

    async def async_load(self) -> None:
        stored = await self.store.async_load() or {}
        self.data = Data.from_store(stored)
        self.rpc_cache = stored.get("rpc") or {}
        self.queue = export.Queue.from_store(stored.get("export"))
        status = stored.get("status") or {}
        parse = lambda key: dt_util.parse_datetime(status[key]) if status.get(key) else None  # noqa: E731
        # Do not restore a rejected login: fetching resumes after a new password or a restart.
        state = status.get("state") or "idle"
        self.status = Status(
            state="idle" if state == "login_failed" else state,
            last_run=parse("last_run"),
            last_success=parse("last_success"),
            last_terminal=parse("last_terminal"),
            message=None if state == "login_failed" else status.get("message"),
            export_state=status.get("export_state") or "off",
            export_at=parse("export_at"),
            export_message=status.get("export_message"),
        )

    async def _async_save(self) -> None:
        s = self.status
        iso = lambda v: v.isoformat() if v else None  # noqa: E731
        await self.store.async_save(
            {
                **self.data.to_store(),
                "rpc": self.rpc_cache,
                "export": self.queue.to_store(),
                "status": {
                    "state": s.state,
                    "last_run": iso(s.last_run),
                    "last_success": iso(s.last_success),
                    "last_terminal": iso(s.last_terminal),
                    "message": s.message,
                    "export_state": s.export_state,
                    "export_at": iso(s.export_at),
                    "export_message": s.export_message,
                },
            }
        )

    # --- schedule ---

    @callback
    def async_start(self) -> None:
        now = dt_util.utcnow()
        stale = self.status.last_success is None or now - self.status.last_success > timedelta(hours=1)
        self._schedule(now + START_DELAY if stale else next_run(now))

    async def async_stop(self) -> None:
        self._stopped = True
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._client:
            await self._client.close()
            self._client = None

    @callback
    def _schedule(self, when: datetime) -> None:
        if self._unsub:
            self._unsub()
        self._unsub = async_track_point_in_time(self.hass, self._async_fire, when)
        self.status.next_run = when
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    async def _async_fire(self, _now: datetime) -> None:
        self._unsub = None
        full = self.status.last_success is None or dt_util.utcnow() - self.status.last_success >= FULL_EVERY
        await self.async_run(full=full)

    async def async_run_now(self) -> bool:
        """Button "Fetch now" (full): not during a run, not within 2 minutes of the last one."""
        if self._lock.locked() or self.status.state == "login_failed":
            return False
        if self.status.last_run and dt_util.utcnow() - self.status.last_run < MANUAL_COOLDOWN:
            return False
        await self.async_run(full=True)
        return True

    # --- fetching ---

    def _get_client(self) -> loga.LogaClient:
        if self._client is None:
            d = self.entry.data
            self._client = loga.LogaClient(d[CONF_URL], d[CONF_USERNAME], d[CONF_PASSWORD], self.rpc_cache)
        return self._client

    async def async_run(self, full: bool = True) -> None:
        async with self._lock:
            started = dt_util.utcnow()
            try:
                client = self._get_client()
                await self._async_fetch_terminal(client)
                self.status.last_terminal = started
                if full:
                    await self._async_fetch_full(client)
                    self.status.last_success = started
                self.status.state = "ok"
                self.status.message = f"{len(self.data.work_absences)} absences, {client.logins} logins since start"
            except loga.LoginRejected as ex:
                _LOGGER.warning("%s - fetching stopped until the password is entered again", ex)
                self.status.state = "login_failed"
                self.status.message = "Login rejected - password expired or changed? Please enter it again."
                self.status.last_run = started
                self.status.next_run = None
                if self._client:
                    await self._client.close()
                    self._client = None
                await self._async_save()
                self.entry.async_start_reauth(self.hass)
                async_dispatcher_send(self.hass, SIGNAL_UPDATED)
                return  # no further attempts, do not lock the account
            except (loga.LogaError, aiohttp.ClientError, TimeoutError, ValueError) as ex:
                _LOGGER.warning("LOGA not available: %s", ex)
                self.status.state = "error"
                self.status.message = f"LOGA not available: {ex}"
            except Exception:  # the schedule must not get stuck on an unexpected error
                _LOGGER.exception("LOGA fetch failed")
                self.status.state = "error"
                self.status.message = "Unexpected error while fetching (see log)."
            self.status.last_run = started
            await self._async_export()
            await self._async_save()
            async_dispatcher_send(self.hass, SIGNAL_UPDATED)
            if not self._stopped:
                self._schedule(next_run(dt_util.utcnow()))

    async def _async_export(self) -> None:
        """Day's state to the export target (only with address and token in the options). Errors only in the status."""
        url = self.entry.options.get(CONF_HOME_URL) or ""
        token = self.entry.options.get(CONF_HOME_TOKEN) or ""
        if not url or not token:
            self.status.export_state, self.status.export_message = "off", None
            return
        try:
            today = dt_util.now().date()
            windows = month_windows(today)
            full = self.data.work_absences_known
            self.queue.offer(export.payload(
                today, self.data.bookings, self.data.accounts, self.data.vacation_left,
                self.data.work_absences if full else None, (windows[0][0], windows[-1][1]) if full else None,
            ))
            self.queue.prune(today)
            if not self.queue.pending:
                if self.status.export_state != "ok":
                    self.status.export_state, self.status.export_message = "ok", None
                return
            result = await export.send(async_get_clientsession(self.hass), url, token, self.queue)
            self.status.export_state, self.status.export_message = result.state, result.message
            if result.state == "ok":
                self.status.export_at = dt_util.utcnow()
            else:
                _LOGGER.warning("Export: %s (%d days waiting)", result.message, len(self.queue.pending))
        except Exception:  # the export must never disturb the fetch
            _LOGGER.exception("Export failed")
            self.status.export_state, self.status.export_message = "error", "Unexpected error (see log)."

    async def _async_fetch_terminal(self, client: loga.LogaClient) -> None:
        terminal = await client.call(lambda c: c.terminal())
        self.data.bookings = worktime.bookings_of(terminal, dt_util.get_default_time_zone())

    async def _async_fetch_full(self, client: loga.LogaClient) -> None:
        today = dt_util.now().date()

        async def fetch(c: loga.LogaClient) -> Data:
            found: dict[str, absences.Absence] = {}
            every: dict[str, absences.Absence] = {}
            for first, last in month_windows(today):
                events = await c.events_in_range(first.isoformat(), last.isoformat())
                for absence in absences.parse(events):
                    found[absence.key] = absence
                for absence in absences.parse(events, wanted=bool):
                    every[absence.key] = absence
            profile = await c.profile()
            raw_accounts = await c.accounts()
            accounts = worktime.accounts_of(raw_accounts)
            if raw_accounts and not accounts:
                _LOGGER.warning("LOGA: time account in an unknown format, keeping the last state: %.300s", raw_accounts)
            return Data(
                absences=sorted(found.values(), key=lambda a: (a.start, a.last, a.kind)),
                work_absences=sorted(every.values(), key=lambda a: (a.start, a.last, a.kind)),
                work_absences_known=True,
                vacation_left=loga.parse_decimal((profile or {}).get("restUrlaub")),
                accounts=worktime.accounts_or_previous(accounts, self.data.accounts),
                bookings=self.data.bookings,
                documents=worktime.documents_of(await c.documents()),
                tasks=worktime.count_of(await c.tasks()),
                ideas=worktime.count_of(await c.unread_ideas()),
                messages=worktime.messages_of(await c.messages()),
            )

        new = await client.call(fetch)
        since = month_windows(today)[0][0]
        new.absences = absences.keep_started(self.data.absences, new.absences, today, since)
        if self.data.work_absences_known:
            new.work_absences = absences.keep_started(self.data.work_absences, new.work_absences, today, since)
        if new.work_absences != self.data.work_absences:
            _LOGGER.info("LOGA: %d absences (before %d)", len(new.work_absences), len(self.data.work_absences))
        self.data = new
