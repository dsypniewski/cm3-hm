"""Config flow for the CM3-HM scale."""

from __future__ import annotations

from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers import selector

from .cm3hm import decode_manufacturer_data
from .const import (
    CONF_BIRTH_MONTH,
    CONF_BIRTH_YEAR,
    CONF_HEIGHT,
    CONF_MAX_WEIGHT,
    CONF_MIN_WEIGHT,
    CONF_SEX,
    DEVICE_NAME,
    DOMAIN,
    SEX_FEMALE,
    SEX_MALE,
)


def is_cm3hm(info: BluetoothServiceInfoBleak) -> bool:
    if info.name == DEVICE_NAME:
        return True
    return any(
        decode_manufacturer_data(cid, bytes(d)) is not None
        for cid, d in info.manufacturer_data.items()
    ) and info.name in ("", None, info.address, DEVICE_NAME)


MONTHS = [str(m) for m in range(1, 13)]


def clean_profile(user_input: dict[str, Any]) -> dict[str, Any]:
    """Store the birth year as an int and drop empty fields."""
    out = {k: v for k, v in user_input.items() if v not in (None, "")}
    if CONF_BIRTH_YEAR in out:
        out[CONF_BIRTH_YEAR] = int(out[CONF_BIRTH_YEAR])
    return out


def validate_profile(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    year, month = user_input.get(CONF_BIRTH_YEAR), user_input.get(CONF_BIRTH_MONTH)
    if month and year is None:
        errors[CONF_BIRTH_YEAR] = "year_required"
    elif year is not None:
        today = date.today()
        if (year, int(month or 1)) > (today.year, today.month):
            errors[CONF_BIRTH_MONTH if month else CONF_BIRTH_YEAR] = "in_future"
    return errors


def profile_schema(defaults: dict[str, Any]) -> vol.Schema:
    def opt(key: str) -> vol.Optional:
        if defaults.get(key) is not None:
            return vol.Optional(key, description={"suggested_value": defaults[key]})
        return vol.Optional(key)

    kg = selector.NumberSelectorConfig(
        min=10, max=250, step=0.1, unit_of_measurement="kg",
        mode=selector.NumberSelectorMode.BOX,
    )
    return vol.Schema(
        {
            opt(CONF_HEIGHT): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=90, max=230, step=1, unit_of_measurement="cm",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            opt(CONF_BIRTH_YEAR): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1900, max=date.today().year, step=1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            opt(CONF_BIRTH_MONTH): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=MONTHS, translation_key="month",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            opt(CONF_SEX): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[SEX_MALE, SEX_FEMALE], translation_key="sex"
                )
            ),
            opt(CONF_MIN_WEIGHT): selector.NumberSelector(kg),
            opt(CONF_MAX_WEIGHT): selector.NumberSelector(kg),
        }
    )


class CM3HMConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._address: str | None = None
        self._discovered: dict[str, str] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        if not is_cm3hm(discovery_info):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self.context["title_placeholders"] = {"name": f"{DEVICE_NAME} ({self._address})"}
        return await self.async_step_profile()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return await self.async_step_profile()

        current = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=False):
            if info.address not in current and is_cm3hm(info):
                self._discovered[info.address] = f"{info.name or DEVICE_NAME} ({info.address})"
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._discovered)}),
        )

    async def async_step_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            profile = clean_profile(user_input)
            if not (errors := validate_profile(profile)):
                return self.async_create_entry(
                    title=f"{DEVICE_NAME} {self._address}",
                    data={CONF_ADDRESS: self._address},
                    options=profile,
                )
        return self.async_show_form(
            step_id="profile",
            data_schema=profile_schema(user_input or {}),
            description_placeholders={"address": self._address or ""},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return CM3HMOptionsFlow()


class CM3HMOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            profile = clean_profile(user_input)
            if not (errors := validate_profile(profile)):
                return self.async_create_entry(data=profile)
        return self.async_show_form(
            step_id="init",
            data_schema=profile_schema(user_input or dict(self.config_entry.options)),
            errors=errors,
        )
