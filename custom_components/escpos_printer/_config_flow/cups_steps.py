"""Configure a shared raw CUPS queue without sending a test page."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT

from .._validation import vol
from ..capabilities import PROFILE_AUTO, PROFILE_CUSTOM, get_profile_choices_dict
from ..const import (
    CONF_CONNECTION_TYPE,
    CONF_CUPS_QUEUE,
    CONF_CUPS_TLS,
    CONF_PROFILE,
    CONF_TIMEOUT,
    CONNECTION_TYPE_CUPS,
    DEFAULT_CUPS_PORT,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from ..printer.config import CupsPrinterConfig
from ..printer.cups_adapter import CupsError, cups_request
from .settings_steps import _make_entry_title


class CupsFlowMixin:
    """Share validation and probing between setup and reconfiguration."""

    hass: Any
    _user_data: dict[str, Any]

    async def async_step_cups(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Check the selected server and queue before saving them."""
        entry = self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None  # type: ignore[attr-defined]
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_CONNECTION_TYPE: CONNECTION_TYPE_CUPS}
            data[CONF_HOST] = user_input[CONF_HOST].strip().lower()
            data[CONF_CUPS_QUEUE] = user_input[CONF_CUPS_QUEUE].strip()
            config = CupsPrinterConfig(
                host=data[CONF_HOST],
                port=data[CONF_PORT],
                queue=data[CONF_CUPS_QUEUE],
                tls=data[CONF_CUPS_TLS],
                timeout=data[CONF_TIMEOUT],
            )
            unique_id = f"cups:{config.host}:{config.port}/{config.queue.casefold()}"
            existing = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, unique_id)
            if existing and existing != entry:
                return self.async_abort(reason="already_configured")  # type: ignore[attr-defined,no-any-return]
            try:
                await cups_request(self.hass, config)
            except ValueError:
                errors["base"] = "cups_invalid"
            except CupsError:
                errors["base"] = "cups_unavailable"
            else:
                if entry:
                    title = entry.title
                    if title == _make_entry_title(dict(entry.data), {}):
                        title = _make_entry_title(data, {})
                    return self.async_update_reload_and_abort(  # type: ignore[attr-defined,no-any-return]
                        entry, unique_id=unique_id, title=title, data={**entry.data, **data}
                    )
                await self.async_set_unique_id(unique_id)  # type: ignore[attr-defined]
                self._abort_if_unique_id_configured()  # type: ignore[attr-defined]
                self._user_data = data
                if data[CONF_PROFILE] == PROFILE_CUSTOM:
                    return await self.async_step_custom_profile()  # type: ignore[attr-defined,no-any-return]
                return await self.async_step_codepage()  # type: ignore[attr-defined,no-any-return]

        values = user_input or (entry.data if entry else {})
        fields: dict[Any, Any] = {
            vol.Required(CONF_HOST): str,
            vol.Required(CONF_PORT, default=values.get(CONF_PORT, DEFAULT_CUPS_PORT)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
            vol.Required(CONF_CUPS_QUEUE): str,
            vol.Required(CONF_CUPS_TLS, default=values.get(CONF_CUPS_TLS, False)): bool,
            vol.Required(CONF_TIMEOUT, default=values.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)): vol.All(
                vol.Coerce(float), vol.Range(min=1, max=300)
            ),
        }
        if not entry:
            profiles = await self.hass.async_add_executor_job(get_profile_choices_dict)
            fields[vol.Optional(CONF_PROFILE, default=values.get(CONF_PROFILE, PROFILE_AUTO))] = (
                vol.In(profiles)
            )
        schema = self.add_suggested_values_to_schema(vol.Schema(fields), values)  # type: ignore[attr-defined]
        return self.async_show_form(step_id="cups", data_schema=schema, errors=errors)  # type: ignore[attr-defined,no-any-return]
