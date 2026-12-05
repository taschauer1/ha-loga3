import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import aiohttp

from loga3 import absences, export
from loga3.manager import Data
from loga3.worktime import Booking

from test_loga import EVENTS

VIENNA = ZoneInfo("Europe/Vienna")
DAY = date(2026, 12, 4)


def booking(time, symbol, text, kind, status, day=DAY):
    h, m = map(int, time.split(":"))
    return Booking(datetime(day.year, day.month, day.day, h, m, tzinfo=VIENNA), symbol, text, kind, status)


BOOKINGS = [
    booking("08:11", "KO", "Kommen", "BEGIN", "PRESENT"),
    booking("11:09", "PA", "Pause Anfang", "BEGIN", "ABSENT"),
    booking("16:00", "GE", "Gehen", "END", "ABSENT", day=date(2026, 12, 3)),  # other day - not part of it
]
WINDOW = (date(2026, 11, 1), date(2027, 12, 31))


def test_all_absence_kinds_for_the_export():
    kinds = [a.kind for a in absences.parse(EVENTS, wanted=bool)]
    assert "Krankenstand" in kinds and "Feiertag" in kinds
    assert len(kinds) > len(absences.parse(EVENTS))


def test_payload_of_a_day():
    items = absences.parse(EVENTS, wanted=bool)
    body = export.payload(DAY, BOOKINGS, {"Saldo Vortag": 105.44, "leer": None}, 58.0, items, WINDOW)
    assert body["day"] == "2026-12-04"
    assert body["bookings"] == [
        {"time": "08:11", "code": "KO", "text": "Kommen", "kind": "BEGIN", "status": "PRESENT", "request": False},
        {"time": "11:09", "code": "PA", "text": "Pause Anfang", "kind": "BEGIN", "status": "ABSENT", "request": False},
    ]
    assert body["accounts"] == {"Saldo Vortag": 105.44}
    assert body["vacationLeft"] == 58.0
    assert body["absences"]["from"] == "2026-11-01" and len(body["absences"]["items"]) == len(items)

    # Without a full fetch: no absences (the receiver keeps its own), no account -> no field.
    bare = export.payload(DAY, BOOKINGS, {}, None, None, None)
    assert set(bare) == {"day", "bookings"}


def test_queue_sends_only_changes_and_keeps_14_days():
    q = export.Queue()
    body = export.payload(DAY, BOOKINGS, {}, None, None, None)
    assert q.offer(body)
    q.accepted(body)
    assert not q.pending
    assert not q.offer(export.payload(DAY, BOOKINGS, {}, None, None, None))  # same state
    assert q.offer(export.payload(DAY, BOOKINGS[:1], {}, None, None, None))  # changed

    q.pending["2026-11-01"] = {"day": "2026-11-01"}
    q.prune(DAY)
    assert sorted(q.pending) == ["2026-12-04"]
    assert export.Queue.from_store(q.to_store()) == q


def test_data_store_keeps_work_absences_and_whether_they_are_known():
    items = absences.parse(EVENTS, wanted=bool)
    restored = Data.from_store(Data(work_absences=items, work_absences_known=True).to_store())
    assert restored.work_absences == items and restored.work_absences_known
    # Storage of 1.0: unknown - then no absences are exported (the receiver would delete them).
    assert not Data.from_store({"absences": []}).work_absences_known


class FakeResponse:
    def __init__(self, status, text=""):
        self.status = status
        self._text = text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = []

    def post(self, url, json, headers, timeout):
        self.calls.append((url, json["day"], headers["Authorization"]))
        status = self.statuses.pop(0)
        if isinstance(status, Exception):
            raise status
        return FakeResponse(status, "rejected")


def queue_with(*days):
    q = export.Queue()
    for d in days:
        q.offer({"day": d, "bookings": []})
    return q


def test_send_oldest_first_and_stop_on_errors():
    q = queue_with("2026-12-04", "2026-12-03")
    session = FakeSession([200, 200])
    result = asyncio.run(export.send(session, "https://receiver.example", "secret", q))
    assert result.state == "ok" and not q.pending
    assert [c[1] for c in session.calls] == ["2026-12-03", "2026-12-04"]
    assert session.calls[0][0] == "https://receiver.example/ingest/work-time"
    assert session.calls[0][2] == "Bearer secret"

    q = queue_with("2026-12-03", "2026-12-04")
    result = asyncio.run(export.send(FakeSession([aiohttp.ClientConnectionError("gone")]), "https://h/", "t", q))
    assert result.state == "error" and len(q.pending) == 2

    q = queue_with("2026-12-03", "2026-12-04")
    result = asyncio.run(export.send(FakeSession([401]), "https://h/", "t", q))
    assert result.state == "error" and "token" in result.message and len(q.pending) == 2

    # 400 = pointless to retry: drop it, the others continue.
    q = queue_with("2026-12-03", "2026-12-04")
    result = asyncio.run(export.send(FakeSession([400, 200]), "https://h/", "t", q))
    assert result.state == "ok" and not q.pending and q.sent == {"2026-12-04": export.fingerprint({"day": "2026-12-04", "bookings": []})}
