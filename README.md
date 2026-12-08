# LOGA3 for Home Assistant

Custom integration for **P&I LOGA3** (LogaHR), the employee self-service portal used by many employers in Germany and
Austria. It reads your absences, today's bookings, remaining vacation, time account and more, read-only, by doing
what your browser does.

> Unofficial. Not affiliated with or endorsed by P&I Personal & Informatik AG. LOGA has no public API; the
> integration logs in like the web UI and may stop working after a LOGA update. Check whether your employer allows
> automated access to the portal.

## Features

| Entity | Content |
|---|---|
| `calendar.loga` | One all-day event per absence (vacation, time off in lieu, training, …), title = kind as shown in LOGA. Public holidays and sick leave only if enabled in the options. |
| `sensor.loga_anwesenheit` | Presence from today's bookings: `out`, `work`, `pause`; attributes `seit`, `letzte_buchung`, `buchungen` and `abwesenheit_heute` (today's absence of any kind, holidays and sick leave included, e.g. `Feiertag`; otherwise empty). |
| `sensor.loga_arbeitszeit_heute` | Booked working time today in hours (without breaks; LOGA's own evaluation may differ). |
| `sensor.loga_resturlaub` | Remaining vacation in days. |
| `sensor.loga_zeitkonto` | Time account in decimal hours (`102,14` in LOGA = 102.14 h); attribute `konten` with all accounts. |
| `sensor.loga_letzte_abrechnung` | Date of the newest document in the personal documents (payslips); the PDFs are not downloaded. |
| `sensor.loga_offene_aufgaben`, `sensor.loga_ungelesene_ideen`, `sensor.loga_mitteilungen` | Open tasks, unread ideas, messages on the start page. |
| `sensor.loga_abruf` | Fetch status (`idle`, `ok`, `login_failed`, `error`) with last/next fetch and export state as attributes. |
| `button.loga_jetzt_abrufen` | Fetch everything now. |

Entity ids and attribute names are German like the LOGA UI and fixed, so automations do not depend on the language
of Home Assistant. Entity names are translated (English, German).

**Schedule** (Home Assistant's time zone): today's bookings every 5 minutes from 06:02 to 22:02, everything else at
most once per hour. Absences cover the previous month to 12 months ahead. If a fetch fails, the last state stays, so
automations that mirror the calendar never delete events just because LOGA is not answering. LOGA only returns
absences that have not started yet; an absence that has begun therefore stays as last known, and only a future one that
LOGA no longer lists counts as cancelled.

**Account safety:** a rejected login is never retried. The integration stops fetching and asks for the new password
(*Re-authenticate*), so it cannot lock your account.

## Installation

HACS: *HACS > ⋮ > Custom repositories*, add `https://github.com/taschauer1/ha-loga3` as type *Integration*, install
*LOGA3*, restart Home Assistant. Manual: copy `custom_components/loga3` to `/config/custom_components/` and restart.

Requires Home Assistant 2026.3 or later.

Then *Settings > Devices & services > Add integration > LOGA3*:

| Field | Example |
|---|---|
| LOGA address | `https://example.pi-asp.de/loga3/` - the address of your LOGA start page (login page) |
| User name | your LOGA user (stored upper case) |
| Password | stored in `/config/.storage` (plain text, like every Home Assistant integration) |

Only the login is checked during setup. The first full fetch loads a large LOGA script (~40 MB) once to find the
current internal identifiers; they are cached until the next LOGA release.

## Options

*Settings > Devices & services > LOGA3 > Configure*:

- **Show public holidays / sick leave in the calendar** - off by default. Takes effect immediately.
- **Export** (optional) - after every fetch the day's state is sent to your own service, for example to keep a
  history of your working time. Leave the address empty or turn it off to disable.

### Export format

`POST <address>ingest/work-time` with `Authorization: Bearer <token>` and JSON:

```json
{
  "day": "2026-12-04",
  "bookings": [{"time": "08:11", "code": "KO", "text": "Kommen", "kind": "BEGIN", "status": "PRESENT", "request": false}],
  "accounts": {"Saldo Vortag": 105.44},
  "vacationLeft": 58.0,
  "absences": {
    "from": "2026-11-01", "to": "2027-12-31",
    "items": [{"kind": "Urlaub", "first": "2026-12-07", "last": "2026-12-07", "days": 1.0, "details": []}]
  }
}
```

- One request per day, only when the state changed. Answer with 2xx to accept.
- `absences` contains every kind (also public holidays and sick leave, regardless of the calendar options) and is
  complete for the window `from`-`to`: absences missing from it were cancelled. It is omitted until the first full
  fetch - keep your stored absences then.
- If the service is not reachable, days are queued and sent later (at most 14 days back). `400` drops the day,
  `401`/`404` and other errors keep it queued. Store idempotently.

## Troubleshooting

```yaml
logger:
  logs:
    custom_components.loga3: debug
```

`sensor.loga_abruf` shows the last error in the attribute `meldung`. "LOGA version changed?" errors mean the web UI
changed in a way the integration does not understand yet - please open an issue.

## Development

```bash
uvx --python 3.14 --with homeassistant==2026.11.3 --with pytest pytest -q tests
```

## License

MIT
