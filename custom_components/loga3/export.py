"""Optional export of the day's state to your own HTTP service (options: address and token).

After every fetch the day's state is sent: bookings, time account, remaining vacation and all absences (including
sick leave and public holidays, regardless of the calendar options) in the window of the last full fetch. The
receiver should store idempotently; the same state is not sent twice (fingerprint per day). If the service is not
reachable, the state stays in the queue (storage of the integration) and goes out with the next fetch - for at most
MAX_DAYS days. A rejection (400) is not retried, 401/404 (token, endpoint disabled) are: that is a setting that can
change.

Payload (POST <url>ingest/work-time, Authorization: Bearer <token>):
  {"day": "2026-12-04",
   "bookings": [{"time": "08:11", "code": "KO", "text": "Kommen", "kind": "BEGIN", "status": "PRESENT", "request": false}],
   "accounts": {"Saldo Vortag": 105.44}, "vacationLeft": 58.0,
   "absences": {"from": "2026-11-01", "to": "2027-12-31",
                "items": [{"kind": "Urlaub", "first": "2026-12-07", "last": "2026-12-07", "days": 1.0, "details": []}]}}
"absences" is missing until the first full fetch; the receiver should then keep its absences. Otherwise the list is
complete for the window: absences missing from it were cancelled.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

import aiohttp

from .absences import Absence
from .worktime import Booking

_LOGGER = logging.getLogger(__name__)

PATH = "ingest/work-time"
MAX_DAYS = 14
TIMEOUT = aiohttp.ClientTimeout(total=20)


def payload(
    day: date,
    bookings: list[Booking],
    accounts: dict[str, float | None],
    vacation_left: float | None,
    absences: list[Absence] | None,
    window: tuple[date, date] | None,
) -> dict:
    """State of one day. absences/window = None: no full fetch yet, the receiver keeps its absences."""
    body: dict = {
        "day": day.isoformat(),
        "bookings": [
            {
                "time": b.at.strftime("%H:%M"),
                "code": b.symbol,
                "text": b.text,
                "kind": b.kind,
                "status": b.status,
                "request": b.request,
            }
            for b in bookings
            if b.at.date() == day
        ],
    }
    known = {k: v for k, v in accounts.items() if v is not None}
    if known:
        body["accounts"] = known
    if vacation_left is not None:
        body["vacationLeft"] = vacation_left
    if absences is not None and window is not None:
        body["absences"] = {
            "from": window[0].isoformat(),
            "to": window[1].isoformat(),
            "items": [
                {"kind": a.kind, "first": a.start.isoformat(), "last": a.last.isoformat(), "days": a.days, "details": list(a.details)}
                for a in absences
            ],
        }
    return body


def fingerprint(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


@dataclass
class Queue:
    """sent: day -> fingerprint of the last accepted state; pending: day -> state still to send."""

    sent: dict[str, str] = field(default_factory=dict)
    pending: dict[str, dict] = field(default_factory=dict)

    def offer(self, body: dict) -> bool:
        """Queue a new state of a day if it differs from the last accepted one."""
        if self.sent.get(body["day"]) == fingerprint(body):
            self.pending.pop(body["day"], None)
            return False
        self.pending[body["day"]] = body
        return True

    def prune(self, today: date) -> None:
        """Days older than MAX_DAYS are dropped."""
        oldest = (today - timedelta(days=MAX_DAYS)).isoformat()
        self.sent = {d: h for d, h in self.sent.items() if d >= oldest}
        self.pending = {d: b for d, b in self.pending.items() if d >= oldest}

    def accepted(self, body: dict) -> None:
        self.sent[body["day"]] = fingerprint(body)
        self.pending.pop(body["day"], None)

    def rejected(self, body: dict) -> None:
        self.pending.pop(body["day"], None)

    def to_store(self) -> dict:
        return {"sent": self.sent, "pending": self.pending}

    @classmethod
    def from_store(cls, data: dict | None) -> Queue:
        data = data or {}
        return cls(sent=dict(data.get("sent") or {}), pending=dict(data.get("pending") or {}))


@dataclass
class Result:
    """state: ok (everything accepted), error (something is still waiting), off (no address/token)."""

    state: str
    message: str | None = None


async def send(session: aiohttp.ClientSession, url: str, token: str, queue: Queue) -> Result:
    """Send all waiting days, oldest first. Stops at the first network or server error."""
    target = (url if url.endswith("/") else url + "/") + PATH
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    for day in sorted(queue.pending):
        body = queue.pending[day]
        try:
            async with session.post(target, json=body, headers=headers, timeout=TIMEOUT) as response:
                if 200 <= response.status < 300:
                    queue.accepted(body)
                    continue
                text = (await response.text())[:200]
        except (aiohttp.ClientError, TimeoutError) as ex:
            return Result("error", f"Export target not reachable: {ex}")
        if response.status == 400:
            # Retrying does not help (e.g. day too old) - drop it so the others do not get stuck.
            _LOGGER.warning("Export target rejected the state of %s: %s", day, text)
            queue.rejected(body)
            continue
        if response.status in (401, 404):
            return Result("error", "Export target refuses - check token and address (integration options)")
        return Result("error", f"Export target answers {response.status}")
    return Result("ok")
