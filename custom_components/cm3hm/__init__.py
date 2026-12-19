"""CM3-HM body scale (broadcast-only BLE, ICOMON protocol)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
import logging
import time
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from .cm3hm import (
    IMPEDANCE_WAIT_S,
    Measurement,
    MeasurementAssembler,
    body_composition,
    decode_manufacturer_data,
)
from .const import (
    CONF_BIRTH_MONTH,
    CONF_BIRTH_YEAR,
    CONF_BIRTHDATE,
    CONF_HEIGHT,
    CONF_MAX_WEIGHT,
    CONF_MIN_WEIGHT,
    CONF_SEX,
    DOMAIN,
    EVENT_MEASUREMENT,
    SEX_MALE,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]

type CM3HMConfigEntry = ConfigEntry[CM3HMScale]


def age_on(year: int | None, month: int | str | None, day: date) -> int | None:
    """Age on `day`, counting the birthday as the 1st of the birth month.

    Without a month, mid-year (1 July) is assumed, so the age is at most
    half a year off.
    """
    if year is None:
        return None
    born = (int(month), 1) if month else (7, 1)
    return day.year - int(year) - ((day.month, day.day) < born)


class CM3HMScale:
    """Turns advertisements into measurements and keeps the latest result."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.address: str = entry.unique_id or ""
        self.signal = f"{DOMAIN}_{entry.entry_id}"
        self.assembler = MeasurementAssembler()
        self.measurement: Measurement | None = None
        self.values: dict[str, Any] = {}
        self.live_weight: float | None = None
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )

    # ---- persistence -----------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data and data.get("measurement"):
            self.measurement = Measurement(**data["measurement"])
            self.values = self._compute(self.measurement)

    # ---- profile -----------------------------------------------------------
    def _compute(self, m: Measurement) -> dict[str, Any]:
        opts = {**self.entry.data, **self.entry.options}
        values: dict[str, Any] = {
            "weight_kg": m.weight_kg,
            "impedance": m.impedance,
            "heart_rate": m.heart_rate,
            "timestamp": m.timestamp,
        }
        height = opts.get(CONF_HEIGHT)
        if height:
            age = age_on(
                opts.get(CONF_BIRTH_YEAR), opts.get(CONF_BIRTH_MONTH),
                date.fromtimestamp(m.timestamp),
            )
            if age is not None and opts.get(CONF_SEX):
                comp = body_composition(
                    m.weight_kg, int(height), opts[CONF_SEX] == SEX_MALE, age,
                    m.impedance or 0.0,
                )
            else:
                comp = {"bmi": body_composition(m.weight_kg, int(height), True, 30, 0.0)["bmi"]}
            values.update(
                {k: round(v, 2) if isinstance(v, float) else v for k, v in comp.items()}
            )
        return values

    @callback
    def async_recompute(self) -> None:
        """Profile changed: recalculate the last measurement."""
        if self.measurement:
            self.values = self._compute(self.measurement)
            async_dispatcher_send(self.hass, self.signal)

    # ---- bluetooth -----------------------------------------------------
    @callback
    def async_on_advertisement(
        self,
        info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        for cid, data in info.manufacturer_data.items():
            frame = decode_manufacturer_data(cid, bytes(data))
            if frame is None:
                continue
            _LOGGER.debug("%s frame %s", info.address, frame.as_dict())
            event, m = self.assembler.feed(frame, time.time())
            if event == "live":
                self.live_weight = self.assembler.live_weight
                async_dispatcher_send(self.hass, self.signal)
            elif event == "stable":
                self._cancel()
                self._cancel_timer = async_call_later(
                    self.hass, IMPEDANCE_WAIT_S, self._async_timeout
                )
            elif event == "complete" and m:
                self._cancel()
                self._finish(m)

    @callback
    def _async_timeout(self, _now: Any) -> None:
        self._cancel_timer = None
        if m := self.assembler.timeout():
            self._finish(m)

    def _cancel(self) -> None:
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _finish(self, m: Measurement) -> None:
        opts = {**self.entry.data, **self.entry.options}
        lo, hi = opts.get(CONF_MIN_WEIGHT), opts.get(CONF_MAX_WEIGHT)
        event_data = {"address": self.address, **asdict(m)}
        # always fire the event, so automations can route weights to other people
        self.hass.bus.async_fire(EVENT_MEASUREMENT, event_data)
        if (lo and m.weight_kg < lo) or (hi and m.weight_kg > hi):
            _LOGGER.debug("ignoring %.2f kg: outside this profile's range", m.weight_kg)
            return
        self.measurement = m
        self.live_weight = None
        self.values = self._compute(m)
        self._store.async_delay_save(lambda: {"measurement": asdict(m)}, 1)
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def async_shutdown(self) -> None:
        self._cancel()


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.1 stored a full birth date; 1.2 stores birth year and month."""
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        options = dict(entry.options)
        if birthdate := options.pop(CONF_BIRTHDATE, None):
            born = date.fromisoformat(birthdate)
            options[CONF_BIRTH_YEAR] = born.year
            options[CONF_BIRTH_MONTH] = str(born.month)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CM3HMConfigEntry) -> bool:
    scale = CM3HMScale(hass, entry)
    await scale.async_load()
    entry.runtime_data = scale
    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            scale.async_on_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=scale.address, connectable=False),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
    )
    entry.async_on_unload(scale.async_shutdown)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: CM3HMConfigEntry) -> None:
    entry.runtime_data.async_recompute()


async def async_unload_entry(hass: HomeAssistant, entry: CM3HMConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
