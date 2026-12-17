"""Evaluate today's bookings and read the other dashboard data.

bookingData (2026-12-02): [{"date": "2026-12-02", "time": "07:57:00", "symbol": {"id": "KO", "text": "Kommen",
"type": "BEGIN", "status": "PRESENT", ...}, "antrag": false, ...}, ...]. Every booking sets the state:
  PA (Pause Anfang = break start)      -> pause
  end symbol with status ABSENT        -> out    (Gehen, Home Office Ende, Bereitschaft Ende, ...)
  everything else                      -> work   (Kommen, Pause Ende, Dienstgang, Arztgang, Home Office Anfang, ...)
Working time = sum of all work sections, the current one up to now. This is the raw booked time; LOGA's own evaluation
(rounding, automatic break deduction) may differ. Times are local time of the LOGA server, read in the time zone of
Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .loga import parse_decimal

PAUSE_BEGIN = "PA"


@dataclass(frozen=True)
class Booking:
    at: datetime
    symbol: str
    text: str
    kind: str  # BEGIN / END
    status: str  # PRESENT / ABSENT
    request: bool = False  # "antrag": requested booking

    def to_store(self) -> dict:
        return {"at": self.at.isoformat(), "symbol": self.symbol, "text": self.text, "kind": self.kind,
                "status": self.status, "request": self.request}

    @classmethod
    def from_store(cls, d: dict) -> Booking:
        return cls(datetime.fromisoformat(d["at"]), d["symbol"], d["text"], d["kind"], d["status"], d.get("request", False))


@dataclass
class DaySummary:
    state: str = "out"  # out, work, pause
    worked: timedelta = field(default_factory=timedelta)
    since: datetime | None = None
    last: Booking | None = None


def bookings_of(data: dict | None, tz: ZoneInfo) -> list[Booking]:
    """Bookings from the web terminal, sorted (the same minute keeps the order)."""
    result = []
    for item in (data or {}).get("bookingData") or []:
        symbol = item.get("symbol") or {}
        try:
            at = datetime.combine(date.fromisoformat(item["date"]), time.fromisoformat(item["time"]), tz)
        except (KeyError, TypeError, ValueError):
            continue
        result.append(Booking(
            at=at, symbol=symbol.get("id") or "", text=symbol.get("text") or symbol.get("id") or "",
            kind=symbol.get("type") or "", status=symbol.get("status") or "", request=bool(item.get("antrag")),
        ))
    return sorted(result, key=lambda b: b.at)


def state_after(b: Booking) -> str:
    if b.symbol == PAUSE_BEGIN:
        return "pause"
    if b.kind == "END" and b.status == "ABSENT":
        return "out"
    return "work"


def summarize(bookings: list[Booking], now: datetime) -> DaySummary:
    """State and working time of the day of `now` (only bookings of that day)."""
    today = now.date()
    s = DaySummary()
    for b in (b for b in bookings if b.at.date() == today and b.at <= now):
        if s.state == "work" and s.since:
            s.worked += b.at - s.since
        s.state, s.since, s.last = state_after(b), b.at, b
    if s.state == "work" and s.since and now > s.since:
        s.worked += now - s.since
    return s


@dataclass(frozen=True)
class Document:
    name: str
    created: date | None
    new: bool

    def to_store(self) -> dict:
        return {"name": self.name, "created": self.created.isoformat() if self.created else None, "new": self.new}

    @classmethod
    def from_store(cls, d: dict) -> Document:
        return cls(d["name"], date.fromisoformat(d["created"]) if d.get("created") else None, bool(d.get("new")))


def documents_of(data: list | None) -> list[Document]:
    """personalCloud/loadFiles: [{"name": "Abrechnung (Arbeitnehmer)", "created": "2026-11-25", "new": false, ...}]"""
    result = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        try:
            created = date.fromisoformat(item["created"]) if item.get("created") else None
        except ValueError:
            created = None
        result.append(Document(item.get("name") or "Dokument", created, bool(item.get("new"))))
    return sorted(result, key=lambda d: d.created or date.min, reverse=True)


def accounts_of(data: list | dict | None) -> dict[str, float | None]:
    """kontos/konto -> {"Saldo Vortag": 102.14} (comma = decimal hours). Two formats:

    until 2026-12: [{"key": "Saldo Vortag", "value": "102,14"}]
    since 2026-12: {"dateKontoMap": {"2026-12-16": [{"kontoName": "Saldo Vortag", "kontoValue": "117,68h"}],
                                     "2026-12-17": [...]}, ...} - one list per day, the latest day counts.
    """
    if isinstance(data, dict):
        per_day = data.get("dateKontoMap")
        if not isinstance(per_day, dict) or not per_day:
            return {}
        data = per_day[max(per_day)]
    result: dict[str, float | None] = {}
    for a in data if isinstance(data, list) else []:
        if not isinstance(a, dict):
            continue
        key = a.get("key") or a.get("kontoName")
        if key:
            result[str(key)] = parse_decimal(a.get("value", a.get("kontoValue")))
    return result


def accounts_or_previous(new: dict[str, float | None], previous: dict[str, float | None]) -> dict[str, float | None]:
    """In the evening LOGA sometimes returns an empty account list ([], seen live on 2026-12-03 from ~19:00, also after a
    new login) - that means "not available right now", not "no account". The last state is kept then."""
    return new or previous


def count_of(data) -> int | None:
    """{"totalItemsCount": 3}, {"text": "0"} or a number."""
    if isinstance(data, (int, float)):
        return int(data)
    if isinstance(data, dict):
        for key in ("totalItemsCount", "text", "count"):
            value = parse_decimal(data.get(key))
            if value is not None:
                return int(value)
    return None


def messages_of(data: list | None) -> list[str]:
    """Texts from loadWelcomeMessage/loadApplicationText; without text (only {"type": "INFO"}) = nothing."""
    texts = []
    for item in data or []:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("message") or "").strip()
            if text:
                texts.append(text)
    return texts
