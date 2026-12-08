"""Absences from calendar/loadEventsInRange.

Response (2026-12-02, range 2026-11-30 to 2027-01-03):
  {"events": {"2026-12-28": [{"description": "Urlaub<br>Ab: 28.12.2026<br>Bis: 30.12.2026<br>",
                              "from": "2026-12-28", "to": "2026-12-30", "color": "#005D3B",
                              "actualVacationDays": 3.00}], ...},
   "eventColors": {...}}
Key = first day, "to" is the last day (inclusive). The kind is only available as text in the first line of the
description (German, as configured in LOGA). Every kind is kept, unknown ones included, with the LOGA text as title;
further lines except "Ab:"/"Bis:" go into the description. Public holidays ("Feiertag") and sick leave ("Kranken…")
are left out of the calendar unless enabled in the options (`select`).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date

_BR = re.compile(r"<br\s*/?>", re.I)
_TAG = re.compile(r"<[^>]+>")
_RANGE_LINE = re.compile(r"^(ab|bis)\s*:", re.I)
HOLIDAY = "feiertag"  # substrings, case-insensitive
SICK_LEAVE = "krank"


@dataclass(frozen=True)
class Absence:
    kind: str  # text from LOGA, e.g. "Urlaub"
    start: date
    last: date  # last day, inclusive
    details: tuple[str, ...] = ()
    days: float | None = None  # actualVacationDays, vacation only
    color: str | None = None

    @property
    def key(self) -> str:
        """Identity of an absence (kind + period)."""
        return f"{self.kind}|{self.start.isoformat()}|{self.last.isoformat()}"

    def to_store(self) -> dict:
        return {
            "kind": self.kind,
            "start": self.start.isoformat(),
            "last": self.last.isoformat(),
            "details": list(self.details),
            "days": self.days,
            "color": self.color,
        }

    @classmethod
    def from_store(cls, data: dict) -> Absence:
        return cls(
            kind=data["kind"],
            start=date.fromisoformat(data["start"]),
            last=date.fromisoformat(data["last"]),
            details=tuple(data.get("details") or ()),
            days=data.get("days"),
            color=data.get("color"),
        )


def is_wanted(kind: str, holidays: bool = False, sick_leave: bool = False) -> bool:
    """Default for the calendar: everything except public holidays and sick leave."""
    folded = kind.casefold()
    if not folded:
        return False
    if HOLIDAY in folded and not holidays:
        return False
    if SICK_LEAVE in folded and not sick_leave:
        return False
    return True


def select(items: list[Absence], holidays: bool = False, sick_leave: bool = False) -> list[Absence]:
    """The absences shown in the calendar, from the list of all kinds."""
    return [a for a in items if is_wanted(a.kind, holidays, sick_leave)]


def on_day(items: list[Absence], day: date) -> list[Absence]:
    """The absences covering the given day, of every kind in the list (holidays and sick leave too)."""
    return [a for a in items if a.start <= day <= a.last]


def keep_started(previous: list[Absence], fetched: list[Absence], today: date, since: date) -> list[Absence]:
    """The fetched absences plus known ones that have already begun (start <= today, last >= since).

    LOGA's calendar only returns absences that have not started yet: on the first day of a vacation it is no
    longer in the response (seen 2026-12-07). A missing absence therefore only counts as cancelled while it is
    still in the future; one that has begun stays as last known.
    """
    found = {a.key: a for a in fetched}
    for absence in previous:
        if absence.key not in found and absence.start <= today and absence.last >= since:
            found[absence.key] = absence
    return sorted(found.values(), key=lambda a: (a.start, a.last, a.kind))


def lines_of(description: str) -> list[str]:
    parts = (html.unescape(_TAG.sub("", p)).strip() for p in _BR.split(description or ""))
    return [p for p in parts if p]


def parse(data: dict | None, wanted=is_wanted) -> list[Absence]:
    """All wanted absences of the response, without duplicates, sorted. wanted=bool: every kind."""
    found: dict[str, Absence] = {}
    for items in ((data or {}).get("events") or {}).values():
        for item in items or []:
            lines = lines_of(item.get("description") or "")
            kind = lines[0] if lines else ""
            if not wanted(kind):
                continue
            try:
                start = date.fromisoformat(item["from"])
                last = date.fromisoformat(item.get("to") or item["from"])
            except (KeyError, TypeError, ValueError):
                continue
            if last < start:
                continue
            days = item.get("actualVacationDays")
            absence = Absence(
                kind=kind,
                start=start,
                last=last,
                details=tuple(line for line in lines[1:] if not _RANGE_LINE.match(line)),
                days=float(days) if isinstance(days, (int, float)) else None,
                color=item.get("color"),
            )
            found[absence.key] = absence
    return sorted(found.values(), key=lambda a: (a.start, a.last, a.kind))
