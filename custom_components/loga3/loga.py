"""Minimal read-only client for LOGA3 (P&I LogaHR).

There is no official API. The client does what the browser does (flows taken from HAR captures of 2026-11-10 and
2026-12-02):

  1. GET  <base>                                 -> session cookie, path of the login module
  2. POST <base>bts/<build>/Login/LoginSrv        -> GWT-RPC login (user + password Base64)
  3. POST <base>private/layout?action=afterlogin  -> main page with the path of L2Main
  4. POST <base>private/xsrf                      -> GWT-RPC getNewXsrfToken
  5. JSON below <base>private/api/dashboard/..., GET with ?xsrf=<token>, POST with {"xsrf": <token>} as body:
     calendar/loadEventsInRange?from=YYYY-MM-DD&to=YYYY-MM-DD        absences (calendar widget)
     myprofileresturlaub/loadProfileInfo?securityId=LPPRURLAUB&maskId=LMAPROFL   remaining vacation
     kontos/konto?securityId=LZWZEITN&maskId=LZWZEITD                time account (e.g. "Saldo Vortag" = "102,14" h)
     terminal/loadConfigDashboard?securityId=LZWZEITW                booking symbols + today's bookings (bookingData)
     personalCloud/loadFiles?securityId=LMAWADOK&maskId=LMADOKMT     personal documents (payslips), list only
     POST digitalAssistant/loadPanelEvents?myOwnTasks=false&…        open tasks (totalItemsCount)
     workspace/loadNumOfUnreadIdeas                                  unread ideas ({"text": "0"})
     common/loadWelcomeMessage, common/loadApplicationText           messages ({"type": "INFO"} without text = empty)

The other services of the web UI (privateRPC/calendarCacheService etc.) are encrypted and not usable.

GWT identifiers (permutation, serialization policy, obfuscated type names) change with every LOGA release and are
therefore read from the scripts. The policy of the XSRF service is only in the ~40 MB main script of L2Main. The
permutation is chosen from the locale/browser mapping in L2Main.nocache.js (de_AT/safari first) so that only one
script is loaded; the caller keeps the result in `rpc_cache` (stored until the next LOGA build).
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import Any
from urllib.parse import urljoin

import aiohttp

SECURITY_ID_TERMINAL = "LZWZEITW"  # web terminal, like the browser
USER_AGENT = (
    # Like a browser, otherwise LOGA may serve a different page; Safari matches the preferred permutation.
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
TIMEOUT = aiohttp.ClientTimeout(total=20)
SCRIPT_TIMEOUT = aiohttp.ClientTimeout(total=300)  # L2Main script, about 40 MB
PREFERRED_PERMUTATIONS = [("de_AT", "safari"), ("de_AT", "gecko1_8"), ("de_DE", "safari"), ("de_DE", "gecko1_8")]

_LOGIN_MODULE = re.compile(r"""src=['"]([^'"]*/bts/[^'"]+/Login/)Login\.nocache\.js""")
_MAIN_MODULE = re.compile(r"""src=['"]([^'"]*/bts/[^'"]+/L2Main/)L2Main\.nocache\.js""")
_HEX32 = re.compile(r"\b[0-9A-F]{32}\b")


class LogaError(Exception):
    """LOGA not reachable or answering differently than expected."""


class LoginRejected(LogaError):
    """Login rejected. Never retry automatically (the account gets locked after failed attempts)."""


class SessionExpired(LogaError):
    """Session expired or XSRF token no longer valid: log in again."""


class RpcOutdated(LogaError):
    """LOGA no longer knows the GWT call (new release under the same path): read the identifiers again."""


def _millis() -> str:
    return str(int(time.time() * 1000))


# --- pure functions (tested) -------------------------------------------------------------------------


def gwt_request(module_base: str, policy: str, service: str, method: str, types: list[str], values: list) -> str:
    """GWT-RPC request (protocol 7, flags 1). Values: strings and booleans only."""
    table: list[str] = []

    def ref(s: str) -> int:
        if s not in table:
            table.append(s)
        return table.index(s) + 1

    payload = [ref(module_base), ref(policy), ref(service), ref(method), len(types)]
    payload += [ref(t) for t in types]
    payload += [(1 if v else 0) if isinstance(v, bool) else ref(v) for v in values]
    escaped = [s.replace("\\", "\\\\").replace("|", "\\!").replace("\0", "\\0") for s in table]
    return "|".join(str(x) for x in [7, 1, len(table), *escaped, *payload, ""])


def permutation_candidates(nocache: str) -> list[str]:
    """Permutations from *.nocache.js: first the preferred ones by the mapping k([locale,agent],perm), then all."""
    variables = dict(re.findall(r"(\w+)='([^']*)'", nocache))
    mapping: dict[tuple[str, str], str] = {}
    for loc, agent, perm in re.findall(r"\[(\w+),(\w+)\],(\w+)\)", nocache):
        key = (variables.get(loc, ""), variables.get(agent, ""))
        if _HEX32.fullmatch(variables.get(perm, "")):
            mapping[key] = variables[perm]
    ordered = [mapping[k] for k in PREFERRED_PERMUTATIONS if k in mapping]
    return list(dict.fromkeys([*ordered, *_HEX32.findall(nocache)]))


def login_rpc_from_script(js: str) -> dict | None:
    """GWT identifiers of the login service from a login permutation script, None if it is not in there."""
    policy = re.search(r"'LoginSrv'[^']{0,80}'([0-9A-F]{32})'", js)
    method_at = js.find("'getLoginResponse'")
    if not policy or method_at < 0:
        return None
    # Obfuscated name of the service interface, right after the 'begin' statistics call
    after = js[policy.start(): policy.start() + 600]
    service = re.search(r"'begin'\)\);[^;]*;\w+\(\w+\.\w+,'([^']+)'\)", after)
    # Type signatures of the parameters: as many string literals after the method name as the call announces
    # (YB(l,7) on 2026-12-09: five strings and two booleans; before that four strings and one boolean)
    window = js[method_at: method_at + 800]
    count = re.search(r"\(\w+,(\d+)\)", window)
    if not count:
        return None
    types = re.findall(r"\(\w+,'([^']*)'\)", window)[: int(count.group(1))]
    if len(types) != int(count.group(1)) or types[:2] != ["a", "a"] or any(t not in ("a", "Z") for t in types):
        return None
    return {"policy": policy.group(1), "service": service.group(1) if service else "_", "types": types}


def login_values(types: list[str], user: str, password_b64: str) -> list:
    """Values for getLoginResponse: user and password first, every further string empty, every boolean false
    (remember me, mobile device) - like the browser's login form."""
    strings = iter([user, password_b64])
    return [next(strings, "") if t == "a" else False for t in types]


def xsrf_policies_from_script(js: str, permutation: str) -> list[str] | None:
    """Candidates for the policy of the XSRF service, None if the service is not in there. Proxies without a fixed
    path (",null,'<policy>'") first - the XSRF service is one of them (the first on 2026-12-02)."""
    if "'getNewXsrfToken'" not in js:
        return None
    preferred = re.findall(r",null,'([0-9A-F]{32})'", js)
    every = re.findall(r"'([0-9A-F]{32})'", js)
    return [p for p in dict.fromkeys([*preferred, *every]) if p != permutation]


def login_result(text: str) -> str | None:
    """None = logged in, otherwise LOGA's error key (e.g. login.error.badloginorpassword)."""
    if not text.startswith("//OK"):
        if "IncompatibleRemoteServiceException" in text:
            raise RpcOutdated("LOGA login: interface changed")
        raise LogaError("LOGA login: server error")
    if "login.error.okloginandpassword" in text:
        return None
    key = re.search(r"login\.[\w.]+", text)
    return key.group(0) if key else "unknown reason"


def xsrf_token(text: str) -> str | None:
    """//OK[2,1,["3","0123…"],1,7] -> last string of the table."""
    if not text.startswith("//OK"):
        return None
    strings = re.findall(r'"([^"]*)"', text)
    return strings[-1] if strings else None


def parse_decimal(value: Any) -> float | None:
    """LOGA numbers come as "102,14", with a unit ("119,68h", since December 2026) or as a number."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(re.sub(r"\s*[A-Za-z]+$", "", value.strip()).replace(".", "").replace(",", "."))
        except ValueError:
            return None
    return None


# --- Client ----------------------------------------------------------------------------------------


class LogaClient:
    """One LOGA session (cookies + XSRF token) that may stay open across fetches. If it expires, `call` logs in
    again once. `rpc_cache` is updated when identifiers are looked up again. Use `async with` or `close()`."""

    def __init__(self, base_url: str, user: str, password: str, rpc_cache: dict | None = None) -> None:
        self.base = base_url if base_url.endswith("/") else base_url + "/"
        self.user = user.strip().upper()  # LOGA user names are upper case and compared exactly
        self.password = password
        self.rpc_cache = rpc_cache if rpc_cache is not None else {}
        self.logins = 0
        self._xsrf: str | None = None
        self._contract: str | None = None  # contract for the web terminal, read once per client
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> LogaClient:
        self._open()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _open(self) -> None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.CookieJar(),
                headers={"User-Agent": USER_AGENT, "Accept-Language": "de-AT,de;q=0.9"},
            )

    async def close(self) -> None:
        if self._session:
            await self._session.close()
        self._session = None
        self._xsrf = None

    async def call(self, fn):
        """fn(self) with a valid session: log in if needed; log in again once if the session expired.
        LoginRejected always propagates (never retry)."""
        if self._xsrf is None:
            await self.login()
        try:
            return await fn(self)
        except SessionExpired:
            await self.login()
            return await fn(self)

    # --- data (requests like the dashboard on 2026-12-02) ---

    async def events_in_range(self, start: str, end: str) -> dict:
        return await self.api("calendar/loadEventsInRange", {"from": start, "to": end})

    async def profile(self) -> dict:
        return await self.api(
            "myprofileresturlaub/loadProfileInfo", {"millis": _millis(), "securityId": "LPPRURLAUB", "maskId": "LMAPROFL"}
        )

    async def accounts(self) -> list:
        return await self.api("kontos/konto", {"millis": _millis(), "securityId": "LZWZEITN", "maskId": "LZWZEITD"})

    async def terminal(self) -> dict:
        """Web terminal: today's bookings (bookingData). loadConfigDashboard always returns the state of the first call
        of a session (seen live on 2026-12-03: after 05:02 the list stayed empty) - it is used once for the contract,
        fresh bookings come from reloadTerminalDataDashboard like in the dashboard."""
        if self._contract is None:
            config = await self.api("terminal/loadConfigDashboard", {"millis": _millis(), "securityId": SECURITY_ID_TERMINAL})
            self._contract = str((config or {}).get("selectedContract") or ((config or {}).get("contracts") or ["1"])[0])
        return await self.api("terminal/reloadTerminalDataDashboard", {"contract": self._contract, "antrag": "false"})

    async def documents(self) -> list:
        """Personal documents (payslips "Abrechnung (Arbeitnehmer)"), list only."""
        return await self.api(
            "personalCloud/loadFiles", {"millis": _millis(), "securityId": "LMAWADOK", "maskId": "LMADOKMT"}
        )

    async def tasks(self) -> dict:
        """Digital assistant: open tasks ({"totalItemsCount": n, ...})."""
        return await self.api(
            "digitalAssistant/loadPanelEvents",
            {"myOwnTasks": "false", "important": "false", "invalidateCache": "true"},
            post=True,
        )

    async def unread_ideas(self) -> dict:
        return await self.api("workspace/loadNumOfUnreadIdeas", {})

    async def messages(self) -> list[dict]:
        """Welcome and application text ({"type": "INFO"} without text if nothing is set)."""
        return [await self.api("common/loadWelcomeMessage", {}), await self.api("common/loadApplicationText", {})]

    # --- login ---

    async def check_credentials(self) -> None:
        """Login only (steps 1-2), without the large main script - for the setup dialog."""
        self._open()
        await self._login_rpc_call()

    async def login(self) -> None:
        """New session: fresh cookies, login, XSRF token."""
        await self.close()
        self._open()
        self.logins += 1
        await self._login_rpc_call()
        layout = await self._text(
            "POST", urljoin(self.base, "private/layout?action=afterlogin"), data=b"",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        main = _MAIN_MODULE.search(layout)
        if not main:
            raise LogaError("LOGA main page not recognized after login")
        self._xsrf = await self._fetch_xsrf(urljoin(self.base, main.group(1)))

    async def _login_rpc_call(self) -> None:
        page = await self._text("GET", self.base)
        match = _LOGIN_MODULE.search(page)
        if not match:
            raise LogaError("LOGA login page not recognized (check the address)")
        module_base = urljoin(self.base, match.group(1))

        for attempt in range(2):
            rpc = self.rpc_cache.get("login")
            if not rpc or rpc.get("module_base") != module_base:
                rpc = await self._discover_login_rpc(module_base)
                self.rpc_cache["login"] = rpc

            body = gwt_request(
                module_base, rpc["policy"], rpc["service"], "getLoginResponse", rpc["types"],
                # The login page sends the password Base64-encoded (UTF-8), not in plain text
                login_values(rpc["types"], self.user, base64.b64encode(self.password.encode()).decode()),
            )
            text = await self._text(
                "POST", urljoin(module_base, "LoginSrv"), data=body.encode(),
                headers=self._gwt_headers(module_base, rpc),
            )
            try:
                error = login_result(text)
            except RpcOutdated:
                # Not a login attempt for LOGA (the call was not understood), so retrying is safe
                self.rpc_cache.pop("login", None)
                if attempt:
                    raise
                continue
            if error is not None:
                raise LoginRejected(f"LOGA login rejected for {self.user}: {error}")
            return

    async def _fetch_xsrf(self, module_base: str) -> str:
        rpc = self.rpc_cache.get("xsrf")
        for attempt in range(2):
            if not rpc or rpc.get("module_base") != module_base:
                rpc = await self._discover_xsrf_rpc(module_base)
                self.rpc_cache["xsrf"] = rpc
            for policy in list(rpc["policies"]):
                text = await self._text(
                    "POST", urljoin(self.base, "private/xsrf"),
                    data=gwt_request(module_base, policy, "_", "getNewXsrfToken", [], []).encode(),
                    headers=self._gwt_headers(module_base, rpc), allow_error=True,
                )
                if token := xsrf_token(text):
                    # move the hit to the front, right on the first try next time
                    rpc["policies"] = [policy, *[p for p in rpc["policies"] if p != policy]]
                    return token
            rpc = None  # stored identifiers no longer match: look them up again once
            self.rpc_cache.pop("xsrf", None)
        raise LogaError("LOGA: no XSRF token received (LOGA version changed?)")

    async def _discover_login_rpc(self, module_base: str) -> dict:
        nocache = await self._text("GET", urljoin(module_base, "Login.nocache.js"))
        for permutation in permutation_candidates(nocache):
            js = await self._text("GET", urljoin(module_base, f"{permutation}.cache.js"), allow_error=True)
            if js and (found := login_rpc_from_script(js)):
                return {"module_base": module_base, "permutation": permutation, **found}
        raise LogaError("LOGA login: GWT identifiers not found (LOGA version changed?)")

    async def _discover_xsrf_rpc(self, module_base: str) -> dict:
        nocache = await self._text("GET", urljoin(module_base, "L2Main.nocache.js"))
        for permutation in permutation_candidates(nocache):
            js = await self._text(
                "GET", urljoin(module_base, f"{permutation}.cache.js"), allow_error=True, timeout=SCRIPT_TIMEOUT
            )
            if not js:
                continue
            policies = await asyncio.to_thread(xsrf_policies_from_script, js, permutation)
            del js
            if policies:
                return {"module_base": module_base, "permutation": permutation, "policies": policies}
        raise LogaError("LOGA: XSRF service not found in the main module (LOGA version changed?)")

    # --- HTTP ---

    async def api(self, path: str, params: dict[str, str], post: bool = False) -> Any:
        """GET with ?xsrf=, POST (like the browser) with {"xsrf": …} as JSON body."""
        if self._xsrf is None or self._session is None:
            raise SessionExpired("not logged in")
        url = urljoin(self.base, f"private/api/dashboard/{path}")
        headers = {**self._origin(), "Accept": "application/json"}
        if post:
            request = self._session.post(
                url, params=params, json={"xsrf": self._xsrf}, headers=headers, allow_redirects=False, timeout=TIMEOUT
            )
        else:
            request = self._session.get(
                url, params={**params, "xsrf": self._xsrf}, headers=headers, allow_redirects=False, timeout=TIMEOUT
            )
        async with request as res:
            raw = await res.read()
            content_type = res.headers.get("Content-Type", "")
            if res.status >= 300 or "json" not in content_type:
                # Expired sessions end up on the login page (redirect, HTML) or in 401/403
                self._xsrf = None
                raise SessionExpired(f"LOGA API {path}: HTTP {res.status} ({content_type or 'no Content-Type'})")
        text = raw.decode("utf-8", errors="replace")
        if "\ufffd" in text:  # some responses are not what their header says
            text = raw.decode("latin-1")
        if not text.strip():
            return None
        return json.loads(text)

    async def _text(
        self, method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
        allow_error: bool = False, timeout: aiohttp.ClientTimeout = TIMEOUT,
    ) -> str:
        assert self._session is not None
        async with self._session.request(
            method, url, data=data, headers={**self._origin(), **(headers or {})}, timeout=timeout
        ) as res:
            if res.status >= 400:
                if allow_error:
                    return ""
                raise LogaError(f"LOGA: HTTP {res.status} for {res.url.path}")
            raw = await res.read()
        # Scripts are ASCII or Latin-1, pages UTF-8. latin-1 never fails and is enough for searching.
        return raw.decode("utf-8") if len(raw) < 1_000_000 and _is_utf8(raw) else raw.decode("latin-1")

    def _origin(self) -> dict[str, str]:
        origin = re.match(r"^https?://[^/]+", self.base)
        return {"Origin": origin.group(0) if origin else self.base, "Referer": self.base}

    @staticmethod
    def _gwt_headers(module_base: str, rpc: dict) -> dict[str, str]:
        return {
            "Content-Type": "text/x-gwt-rpc; charset=UTF-8",
            "X-GWT-Module-Base": module_base,
            "X-GWT-Permutation": rpc["permutation"],
        }


def _is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True
