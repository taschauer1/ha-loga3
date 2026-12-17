from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from loga3 import absences, loga
from loga3 import worktime
from loga3.manager import Data, month_windows, next_run

VIENNA = ZoneInfo("Europe/Vienna")
MODULE = "https://example.pi-asp.de/loga3/bts/20260717093805985/L2Main/"

# Excerpt from L2Main.nocache.js (2026-12-02): variables and the mapping k([locale,agent],permutation)
NOCACHE = (
    "jc='safari',kc='gecko',lc='gecko1_8',Mb='de_DE',oc='es_ES',pc='08E5FB2E4411C7D3B270F7C12DE33650',"
    "Kc='de_AT',Lc='6C73AA1BC13CA3FC2E8C133D833E8699',Rc='76A3E8B55EAABD2946ED34026E252470',"
    "Bc='42E148B665B3A291D078D166A2A0820E',xd='EFAD3C7DCF4BD887860AA7097669781B';"
    "try{k([oc,jc],pc);k([Mb,jc],Bc);k([Kc,jc],Lc);k([Mb,lc],Rc);k([Kc,lc],xd);}"
)


def test_xsrf_request_is_byte_identical_to_the_browser():
    # from the HAR of 2026-12-02
    expected = (
        "7|1|4|https://example.pi-asp.de/loga3/bts/20260717093805985/L2Main/|210577F3DEBA0E5BB6F2FD176A940671|_|"
        "getNewXsrfToken|1|2|3|4|0|"
    )
    assert loga.gwt_request(MODULE, "210577F3DEBA0E5BB6F2FD176A940671", "_", "getNewXsrfToken", [], []) == expected


def test_login_request_shape_matches_the_browser():
    body = loga.gwt_request(
        "https://x/Login/", "E1DE55D613C4F27162BFDC93ACEC979B", "_", "getLoginResponse",
        ["a", "a", "a", "a", "Z"], ["USER", "cGFzcw==", "", "", False],
    )
    # Browser: 7|1|9|<module>|<policy>|_|getLoginResponse|a|Z|<user>|<pw>||1|2|3|4|5|5|5|5|5|6|7|8|9|9|0|
    assert body == "7|1|9|https://x/Login/|E1DE55D613C4F27162BFDC93ACEC979B|_|getLoginResponse|a|Z|USER|cGFzcw==||1|2|3|4|5|5|5|5|5|6|7|8|9|9|0|"


def _login_script(count: int, types: list[str]) -> str:
    params = "".join(f"KB(m,''+AB(m,'{t}'));" for t in types)
    return (
        "x=dg('LoginSrv',null,'7B912D54240CCFE040E117D44D55322D');"
        f"function mK(b,c){{var k,l,m;l=new ZB(b,'getLoginResponse');try{{m=YB(l,{count});{params}"
        "KB(m,''+AB(m,c));KB(m,''+AB(m,d));OB(m.a,h?'1':'0');XB(l,j,(mC(),iC))}catch(a){}}"
    )


def test_login_rpc_reads_as_many_types_as_announced():
    # 2026-12-09: five strings, two booleans (as in the LOGA script); before: four strings, one boolean
    new = loga.login_rpc_from_script(_login_script(7, ["a"] * 5 + ["Z", "Z"]))
    assert new["policy"] == "7B912D54240CCFE040E117D44D55322D"
    assert new["types"] == ["a", "a", "a", "a", "a", "Z", "Z"]
    assert loga.login_rpc_from_script(_login_script(5, ["a"] * 4 + ["Z"]))["types"] == ["a", "a", "a", "a", "Z"]
    assert loga.login_rpc_from_script(_login_script(7, ["a"] * 5)) is None


def test_login_values_follow_the_types():
    assert loga.login_values(["a"] * 5 + ["Z", "Z"], "USER", "cGFzcw==") == ["USER", "cGFzcw==", "", "", "", False, False]
    assert loga.login_values(["a"] * 4 + ["Z"], "USER", "cGFzcw==") == ["USER", "cGFzcw==", "", "", False]


def test_outdated_login_call_is_recognized():
    ex = '//EX[2,1,["com.google.gwt.user.client.rpc.IncompatibleRemoteServiceException/3936916533","out of date"],0,7]'
    try:
        loga.login_result(ex)
        raise AssertionError("expected RpcOutdated")
    except loga.RpcOutdated:
        pass
    try:
        loga.login_result('//EX[1,["java.lang.NullPointerException"],0,7]')
        raise AssertionError("expected LogaError")
    except loga.RpcOutdated:
        raise AssertionError("not an interface change")
    except loga.LogaError:
        pass


def test_permutation_for_de_at_safari_comes_first():
    candidates = loga.permutation_candidates(NOCACHE)
    assert candidates[:4] == [
        "6C73AA1BC13CA3FC2E8C133D833E8699",
        "EFAD3C7DCF4BD887860AA7097669781B",
        "42E148B665B3A291D078D166A2A0820E",
        "76A3E8B55EAABD2946ED34026E252470",
    ]
    assert "08E5FB2E4411C7D3B270F7C12DE33650" in candidates


def test_xsrf_policy_candidates_prefer_proxies_without_path():
    js = (
        "x='getNewXsrfToken';b='AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';"
        "(n6r).call(this,(J9()),null,'210577F3DEBA0E5BB6F2FD176A940671',(o));"
        "p='6C73AA1BC13CA3FC2E8C133D833E8699'"
    )
    assert loga.xsrf_policies_from_script(js, "6C73AA1BC13CA3FC2E8C133D833E8699") == [
        "210577F3DEBA0E5BB6F2FD176A940671",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    ]
    assert loga.xsrf_policies_from_script("kein Dienst", "x") is None


def test_login_and_xsrf_responses():
    ok = '//OK[5,2,2,2,0,0,1,0,4,0,3,2,2,1,["6","","login.error.okloginandpassword","Max Muster","MMUSTER"],1,7]'
    assert loga.login_result(ok) is None
    assert loga.login_result('//OK[1,["login.error.badloginorpassword"],1,7]') == "login.error.badloginorpassword"
    assert loga.xsrf_token('//OK[2,1,["3","0123456789ABCDEF0123456789ABCDEF"],1,7]') == "0123456789ABCDEF0123456789ABCDEF"
    assert loga.xsrf_token("//EX[...]") is None


def test_parse_decimal():
    assert loga.parse_decimal("102,14") == 102.14
    assert loga.parse_decimal("-1.234,5") == -1234.5
    assert loga.parse_decimal(58.0) == 58.0
    assert loga.parse_decimal("") is None


# Response of calendar/loadEventsInRange (2026-12-02), extended by kinds not seen there
EVENTS = {
    "events": {
        "2026-12-28": [{"description": "Urlaub<br>Ab: 28.12.2026<br>Bis: 30.12.2026<br>", "from": "2026-12-28",
                        "to": "2026-12-30", "color": "#005D3B", "actualVacationDays": 3.00}],
        "2026-12-25": [{"description": "Feiertag<br>Ab: 25.12.2026<br>Bis: 25.12.2026<br>", "from": "2026-12-25",
                        "to": "2026-12-25", "color": "#51937C"}],
        "2026-12-07": [{"description": "Urlaub<br>Ab: 07.12.2026<br>Bis: 07.12.2026<br>", "from": "2026-12-07",
                        "to": "2026-12-07", "color": "#005D3B", "actualVacationDays": 1.00},
                       {"description": "Zeitausgleich<br>Ab: 07.12.2026<br>Bis: 07.12.2026<br>beantragt<br>",
                        "from": "2026-12-07", "to": "2026-12-07", "color": "#123456"}],
        "2026-12-14": [{"description": "Krankenstand<br>Ab: 14.12.2026<br>Bis: 15.12.2026<br>", "from": "2026-12-14",
                        "to": "2026-12-15"}],
        "2026-12-16": [{"description": "Fortbildung &amp; Kurs<br>Ab: 16.12.2026<br>Bis: 17.12.2026<br>",
                        "from": "2026-12-16", "to": "2026-12-17"}],
    },
    "eventColors": {},
}


def test_absences_without_holidays_and_sick_leave():
    result = absences.parse(EVENTS)
    assert [(a.kind, a.start, a.last) for a in result] == [
        ("Urlaub", date(2026, 12, 7), date(2026, 12, 7)),
        ("Zeitausgleich", date(2026, 12, 7), date(2026, 12, 7)),
        ("Fortbildung & Kurs", date(2026, 12, 16), date(2026, 12, 17)),
        ("Urlaub", date(2026, 12, 28), date(2026, 12, 30)),
    ]
    za = result[1]
    assert za.details == ("beantragt",)
    assert result[3].days == 3.0
    assert absences.Absence.from_store(za.to_store()) == za


def test_duplicates_from_overlapping_months_are_merged():
    assert len(absences.parse({"events": {"a": EVENTS["events"]["2026-12-28"] * 2}})) == 1
    assert absences.parse(None) == []
    assert absences.parse({"events": {"x": [{"description": "Urlaub", "from": "kaputt"}]}}) == []


def test_month_windows_from_previous_month_one_year_ahead():
    windows = month_windows(date(2026, 1, 15), months_ahead=2)
    assert windows == [
        (date(2025, 12, 1), date(2025, 12, 31)),
        (date(2026, 1, 1), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 28)),
        (date(2026, 3, 1), date(2026, 3, 31)),
    ]
    assert len(month_windows(date(2026, 12, 2))) == 14


def test_next_run_every_five_minutes_during_the_day():
    utc = timezone.utc
    # Winter, UTC+1: 10:30 Vienna -> 10:32, 10:32 -> 10:37, 10:59 -> 11:02
    assert next_run(datetime(2026, 12, 2, 9, 30, tzinfo=utc), VIENNA) == datetime(2026, 12, 2, 9, 32, tzinfo=utc)
    assert next_run(datetime(2026, 12, 2, 9, 32, tzinfo=utc), VIENNA) == datetime(2026, 12, 2, 9, 37, tzinfo=utc)
    assert next_run(datetime(2026, 12, 2, 9, 59, tzinfo=utc), VIENNA) == datetime(2026, 12, 2, 10, 2, tzinfo=utc)
    # 21:58 -> 22:02 (last tick), 22:02 -> next day 06:02, 03:00 -> 06:02
    assert next_run(datetime(2026, 12, 2, 20, 58, tzinfo=utc), VIENNA) == datetime(2026, 12, 2, 21, 2, tzinfo=utc)
    assert next_run(datetime(2026, 12, 2, 21, 2, tzinfo=utc), VIENNA) == datetime(2026, 12, 3, 5, 2, tzinfo=utc)
    assert next_run(datetime(2026, 12, 2, 2, 0, tzinfo=utc), VIENNA) == datetime(2026, 12, 2, 5, 2, tzinfo=utc)


# bookingData from loadConfigDashboard (2026-12-02, shortened)
def _b(time, sid, text, kind, status, antrag=False):
    return {"date": "2026-12-02", "time": time, "antrag": antrag,
            "symbol": {"id": sid, "text": text, "type": kind, "status": status}}


TERMINAL = {"bookingData": [
    _b("07:57:00", "KO", "Kommen", "BEGIN", "PRESENT"),
    _b("11:08:00", "PA", "Pause Anfang", "BEGIN", "ABSENT"),
    _b("11:23:00", "PE", "Pause Ende", "END", "PRESENT"),
    _b("18:03:00", "GE", "Gehen", "END", "ABSENT"),
], "contracts": ["1"], "selectedContract": "1"}


def at(h, m):
    return datetime(2026, 12, 2, h, m, tzinfo=VIENNA)


def test_workday_from_the_har():
    bookings = worktime.bookings_of(TERMINAL, VIENNA)
    s = worktime.summarize(bookings, at(20, 0))
    assert s.state == "out" and s.last.text == "Gehen"
    assert s.worked == timedelta(hours=9, minutes=51)  # 07:57-11:08 + 11:23-18:03
    assert worktime.summarize(bookings, at(11, 15)).state == "pause"
    during = worktime.summarize(bookings, at(12, 23))
    assert during.state == "work" and during.worked == timedelta(hours=4, minutes=11)
    assert worktime.summarize(bookings, datetime(2026, 12, 3, 8, 0, tzinfo=VIENNA)).state == "out"  # other day
    assert worktime.Booking.from_store(bookings[0].to_store()) == bookings[0]


def test_home_office_and_errands_count_as_work():
    t = {"bookingData": [_b("08:00:00", "HA", "Home Office Anfang", "BEGIN", "PRESENT"),
                         _b("10:00:00", "DA", "Dienstgang Anfang", "BEGIN", "ABSENT"),
                         _b("12:00:00", "HE", "Home Office Ende", "END", "ABSENT")]}
    s = worktime.summarize(worktime.bookings_of(t, VIENNA), at(13, 0))
    assert s.state == "out" and s.worked == timedelta(hours=4)


def test_documents_accounts_counts_messages():
    docs = worktime.documents_of([
        {"name": "Abrechnung (Arbeitnehmer)", "created": "2026-10-23", "new": False},
        {"name": "Abrechnung (Arbeitnehmer)", "created": "2026-11-25", "new": True},
    ])
    assert docs[0].created == date(2026, 11, 25) and docs[0].new
    assert worktime.accounts_of([{"key": "Saldo Vortag", "value": "102,14"}]) == {"Saldo Vortag": 102.14}
    assert worktime.count_of({"totalItemsCount": 0}) == 0
    assert worktime.count_of({"type": "INFO", "text": "3"}) == 3
    assert worktime.count_of(None) is None
    assert worktime.messages_of([{"type": "INFO"}, {"type": "INFO", "text": " Wartung am Freitag "}]) == ["Wartung am Freitag"]


def test_data_store_roundtrip_and_old_format():
    d = Data(accounts={"Saldo Vortag": 102.14}, bookings=worktime.bookings_of(TERMINAL, VIENNA), tasks=2,
             documents=worktime.documents_of([{"name": "x", "created": "2026-11-25"}]))
    assert Data.from_store(d.to_store()) == d
    assert d.balance == ("Saldo Vortag", 102.14)
    old = Data.from_store({"balance": 102.14, "balance_label": "Saldo Vortag", "vacation_left": 58.0})
    assert old.accounts == {"Saldo Vortag": 102.14} and old.vacation_left == 58.0


def test_terminal_reads_the_contract_once_and_then_reloads():
    # loadConfigDashboard keeps the first state of a session (2026-12-03) - bookings only via reload
    import asyncio

    client = loga.LogaClient("https://x.example/loga3", "test", "geheim")
    calls = []

    async def api(path, params, post=False):
        calls.append((path, dict(params)))
        if path == "terminal/loadConfigDashboard":
            return {"contracts": ["7"], "selectedContract": "7", "bookingData": []}
        return {"bookingData": [{"date": "2026-12-03", "time": "07:58:00", "symbol": {"id": "KO"}}]}

    client.api = api
    for _ in range(2):
        data = asyncio.run(client.terminal())
        assert data["bookingData"][0]["time"] == "07:58:00"
    assert [p for p, _ in calls] == [
        "terminal/loadConfigDashboard", "terminal/reloadTerminalDataDashboard", "terminal/reloadTerminalDataDashboard"]
    assert calls[1][1] == {"contract": "7", "antrag": "false"}


def test_empty_account_list_keeps_the_last_balance():
    # LOGA sometimes returns [] in the evening (2026-12-03) - the time account must not disappear then
    # Format since 2026-12 (live answer of 2026-12-17): one list per day, the latest day counts, unit "h".
    per_day = {
        "dateFrom": "2026-12-16",
        "dateKontoMap": {
            "2026-12-17": [{"kontoName": "Saldo Vortag", "kontoValue": "119,68h", "status": "NOT_DEFINED"}],
            "2026-12-16": [{"kontoName": "Saldo Vortag", "kontoValue": "117,68h", "status": "NOT_DEFINED"}],
        },
        "showYesterdayAsDefault": False,
    }
    assert worktime.accounts_of(per_day) == {"Saldo Vortag": 119.68}
    assert worktime.accounts_of({"dateKontoMap": {"2026-12-17": [{"kontoName": "Saldo", "kontoValue": "-3,5 h"}]}}) == {
        "Saldo": -3.5
    }
    assert worktime.accounts_of({"dateKontoMap": {}}) == {}
    assert worktime.accounts_of({"something": "else"}) == {}
    previous = worktime.accounts_of([{"key": "Saldo Vortag", "value": "103,99"}])
    assert worktime.accounts_or_previous(worktime.accounts_of([]), previous) == {"Saldo Vortag": 103.99}
    assert worktime.accounts_or_previous(worktime.accounts_of(None), previous) == {"Saldo Vortag": 103.99}
    fresh = worktime.accounts_of([{"key": "Saldo Vortag", "value": "104,5"}])
    assert worktime.accounts_or_previous(fresh, previous) == {"Saldo Vortag": 104.5}


def test_started_absences_stay_when_loga_drops_them():
    def a(kind, start, last):
        return absences.Absence(kind=kind, start=date.fromisoformat(start), last=date.fromisoformat(last))

    today = date(2026, 12, 7)
    since = date(2026, 11, 1)
    previous = [
        a("Urlaub", "2026-10-20", "2026-10-31"),  # before the window: dropped
        a("Urlaub", "2026-11-10", "2026-11-12"),  # past, in the window: kept
        a("Urlaub", "2026-12-07", "2026-12-07"),  # today: kept although LOGA no longer returns it
        a("Urlaub", "2026-12-05", "2026-12-09"),  # running: kept
        a("Urlaub", "2026-12-15", "2026-12-15"),  # future and missing: cancelled
        a("Urlaub", "2026-12-23", "2026-12-23"),
    ]
    fetched = [a("Urlaub", "2026-12-23", "2026-12-23"), a("Zeitausgleich", "2026-12-24", "2026-12-24")]
    result = absences.keep_started(previous, fetched, today, since)
    assert [(x.start.isoformat(), x.last.isoformat()) for x in result] == [
        ("2026-11-10", "2026-11-12"),
        ("2026-12-05", "2026-12-09"),
        ("2026-12-07", "2026-12-07"),
        ("2026-12-23", "2026-12-23"),
        ("2026-12-24", "2026-12-24"),
    ]
    assert absences.keep_started([], fetched, today, since) == fetched


def test_absences_on_a_day_include_every_kind():
    def a(kind, start, last):
        return absences.Absence(kind=kind, start=date.fromisoformat(start), last=date.fromisoformat(last))

    items = [a("Urlaub", "2026-12-07", "2026-12-07"), a("Feiertag", "2026-12-08", "2026-12-08"),
             a("Krankenstand", "2026-12-08", "2026-12-10")]
    assert [x.kind for x in absences.on_day(items, date(2026, 12, 8))] == ["Feiertag", "Krankenstand"]
    assert [x.kind for x in absences.on_day(items, date(2026, 12, 10))] == ["Krankenstand"]
    assert absences.on_day(items, date(2026, 12, 11)) == []


def test_calendar_filter_follows_the_options():
    every = absences.parse(EVENTS, wanted=bool)
    data = Data(absences=absences.parse(EVENTS), work_absences=every, work_absences_known=True)
    kinds = lambda items: sorted({a.kind for a in items})  # noqa: E731
    # Default = the previous fixed behaviour: everything except public holidays and sick leave.
    assert data.calendar_absences(False, False) == data.absences
    assert kinds(data.calendar_absences(True, False)) == ["Feiertag", "Fortbildung & Kurs", "Urlaub", "Zeitausgleich"]
    assert kinds(data.calendar_absences(False, True)) == ["Fortbildung & Kurs", "Krankenstand", "Urlaub", "Zeitausgleich"]
    assert data.calendar_absences(True, True) == every
    # Storage of 1.0 (list of all kinds unknown): only the default selection, regardless of the options.
    old = Data(absences=absences.parse(EVENTS))
    assert old.calendar_absences(True, True) == old.absences


def test_setup_address_must_be_https():
    from loga3.config_flow import normalize_url

    assert normalize_url(" https://example.pi-asp.de/loga3 ") == "https://example.pi-asp.de/loga3/"
    assert normalize_url("https://example.pi-asp.de/loga3/") == "https://example.pi-asp.de/loga3/"
    assert normalize_url("http://example.pi-asp.de/loga3/") is None
    assert normalize_url("https://") is None
