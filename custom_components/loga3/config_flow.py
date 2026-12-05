"""Setup: LOGA address and credentials. Only the login is checked, once per attempt (account lock).

Options: which absence kinds the calendar shows, and address and token for the optional export (export.py). Without a
token there is no export. The manager reads the options on every access - no reload needed.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import loga
from .const import CONF_HOME_TOKEN, CONF_HOME_URL, CONF_INCLUDE_HOLIDAYS, CONF_INCLUDE_SICK_LEAVE, DOMAIN

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
        vol.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(autocomplete="username")),
        vol.Required(CONF_PASSWORD): PASSWORD,
    }
)
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD})
TOKEN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off"))
URL_EXAMPLE = "https://example.pi-asp.de/loga3/"


def normalize_url(url: str) -> str | None:
    """Address of the LOGA start page with a trailing slash, None if it is not an https address."""
    url = url.strip()
    if not url.startswith("https://") or len(url) <= len("https://"):
        return None
    return url if url.endswith("/") else url + "/"


async def _check(url: str, username: str, password: str) -> str | None:
    try:
        async with loga.LogaClient(url, username, password) as client:
            await client.check_credentials()
    except loga.LoginRejected as ex:
        _LOGGER.warning("%s", ex)
        return "invalid_auth"
    except (loga.LogaError, aiohttp.ClientError, TimeoutError) as ex:
        _LOGGER.warning("LOGA not reachable during setup: %s", ex)
        return "cannot_connect"
    return None


class LogaConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> LogaOptionsFlow:
        return LogaOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = normalize_url(user_input[CONF_URL])
            username = user_input[CONF_USERNAME].strip().upper()
            if url is None:
                errors[CONF_URL] = "invalid_url"
            else:
                await self.async_set_unique_id(username)
                self._abort_if_unique_id_configured()
                if (error := await _check(url, username, user_input[CONF_PASSWORD])) is None:
                    return self.async_create_entry(
                        title="LOGA3",
                        data={CONF_URL: url, CONF_USERNAME: username, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                    )
                errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
            description_placeholders={"example": URL_EXAMPLE},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            if (error := await _check(entry.data[CONF_URL], entry.data[CONF_USERNAME], user_input[CONF_PASSWORD])) is None:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]})
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"username": entry.data[CONF_USERNAME]},
        )


class LogaOptionsFlow(OptionsFlow):
    """Calendar filter and export (address and token; empty = off). An empty token field keeps the stored token."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            filters = {
                CONF_INCLUDE_HOLIDAYS: bool(user_input.get(CONF_INCLUDE_HOLIDAYS)),
                CONF_INCLUDE_SICK_LEAVE: bool(user_input.get(CONF_INCLUDE_SICK_LEAVE)),
            }
            url = (user_input.get(CONF_HOME_URL) or "").strip()
            token = (user_input.get(CONF_HOME_TOKEN) or "").strip() or current.get(CONF_HOME_TOKEN, "")
            if user_input.get("disable"):
                return self.async_create_entry(data={**filters, CONF_HOME_URL: url})
            if url and not url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
                errors[CONF_HOME_URL] = "invalid_url"
            else:
                return self.async_create_entry(data={**filters, CONF_HOME_URL: url, CONF_HOME_TOKEN: token})
        schema = vol.Schema(
            {
                vol.Optional(CONF_INCLUDE_HOLIDAYS, default=current.get(CONF_INCLUDE_HOLIDAYS, False)): bool,
                vol.Optional(CONF_INCLUDE_SICK_LEAVE, default=current.get(CONF_INCLUDE_SICK_LEAVE, False)): bool,
                vol.Optional(CONF_HOME_URL, default=current.get(CONF_HOME_URL, "")): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.URL)
                ),
                vol.Optional(CONF_HOME_TOKEN): TOKEN,
                vol.Optional("disable", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={"state": "✔" if current.get(CONF_HOME_TOKEN) else "–"},
        )
