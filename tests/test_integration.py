"""End-to-end tests inside Home Assistant with simulated CM3-HM advertisements."""

from datetime import timedelta
import time

import pytest

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from habluetooth import BluetoothServiceInfoBleak
from habluetooth.central_manager import get_manager
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.setup import async_setup_component
import homeassistant.util.dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.cm3hm.const import DOMAIN, EVENT_MEASUREMENT

ADDR = "AA:BB:CC:DD:EE:FF"
CID = 0xA0AC
PROFILE = {"height": 170, "birth_year": 1990, "birth_month": "1", "sex": "male"}


def frame(value: int, typ: int) -> bytes:
    p = value.to_bytes(4, "big") + bytes([typ])
    p += bytes([sum(p) & 0x1F])
    return bytes.fromhex("FFEEDDCCBBAA") + bytes(b ^ 0xA0 for b in p)


def weight(g: int, stable: bool) -> bytes:
    # flags as captured from a real CM3-HM: kg division 3, lb division 4
    return frame((int(stable) << 31) | (4 << 21) | (3 << 18) | g, 0xAD)


_n = 0


def info(data: bytes, name: str = "CM3-HM") -> BluetoothServiceInfoBleak:
    global _n
    _n += 1
    adv = AdvertisementData(
        local_name=name, manufacturer_data={CID: data}, service_data={},
        service_uuids=[], tx_power=None, rssi=-60 - _n % 3, platform_data=(),
    )
    return BluetoothServiceInfoBleak(
        name=name, address=ADDR, rssi=adv.rssi, manufacturer_data={CID: data},
        service_data={}, service_uuids=[], source="local",
        device=BLEDevice(ADDR, name, None), advertisement=adv,
        connectable=False, time=time.monotonic(), tx_power=None,
    )


def inject(hass: HomeAssistant, data: bytes) -> None:
    get_manager().scanner_adv_received(info(data))


async def setup_entry(hass, options=PROFILE, minor_version=2):
    await async_setup_component(hass, "bluetooth", {})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDR, minor_version=minor_version,
                            data={CONF_ADDRESS: ADDR}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def state(hass, key):
    return hass.states.get(f"sensor.cm3_hm_scale_{key}")


async def test_full_measurement(hass: HomeAssistant) -> None:
    await setup_entry(hass)
    events = async_capture_events(hass, EVENT_MEASUREMENT)
    for g in (30000, 70200, 74700):
        inject(hass, weight(g, False))
    for _ in range(3):
        inject(hass, weight(74800, True))
    inject(hass, frame((550 << 16) | 7, 0xA6))
    await hass.async_block_till_done()

    assert float(state(hass, "weight").state) == 74.8
    assert float(state(hass, "impedance").state) == 550
    # reference values from the original native library (age 36 on today's date)
    age = dt_util.now().year - 1990 - ((dt_util.now().month, dt_util.now().day) < (1, 1))
    assert age >= 30
    assert float(state(hass, "bmi").state) == 25.9
    assert float(state(hass, "body_fat").state) > 0
    assert float(state(hass, "target_weight").state) == 63.6
    assert state(hass, "last_measurement").state not in ("unknown", "unavailable")
    assert len(events) == 1 and events[0].data["weight_kg"] == 74.8


async def test_reference_values_age_30(hass: HomeAssistant) -> None:
    """Born in this month 30 years ago, so the user is exactly 30."""
    today = dt_util.now().date()
    await setup_entry(hass, {**PROFILE, "birth_year": today.year - 30,
                             "birth_month": str(today.month)})
    inject(hass, weight(74800, True))
    inject(hass, frame((550 << 16) | 7, 0xA6))
    await hass.async_block_till_done()
    want = {"body_fat": 24.0, "muscle": 72.3, "subcutaneous_fat": 17.1,
            "visceral_fat": 11.0, "bone_mass": 2.8, "body_water": 53.8,
            "protein": 18.5, "skeletal_muscle": 39.0, "basal_metabolic_rate": 1625,
            "body_age": 36, "obesity_degree": 117}
    got = {k: float(state(hass, k).state) for k in want}
    assert got == {k: float(v) for k, v in want.items()}


async def test_weight_only_after_timeout(hass: HomeAssistant) -> None:
    await setup_entry(hass)
    inject(hass, weight(80100, True))
    await hass.async_block_till_done()
    assert state(hass, "weight").state == "unknown"          # waits for impedance
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert float(state(hass, "weight").state) == 80.1
    assert state(hass, "body_fat").state == "unknown"


async def test_weight_range_filter(hass: HomeAssistant) -> None:
    await setup_entry(hass, {**PROFILE, "min_weight": 60, "max_weight": 90})
    events = async_capture_events(hass, EVENT_MEASUREMENT)
    inject(hass, weight(45300, True))
    inject(hass, frame((610 << 16) | 7, 0xA6))
    await hass.async_block_till_done()
    assert state(hass, "weight").state == "unknown"
    assert len(events) == 1                        # still reported as an event


async def test_options_recompute(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    inject(hass, weight(74800, True))
    inject(hass, frame((550 << 16) | 7, 0xA6))
    await hass.async_block_till_done()
    before = state(hass, "body_fat").state
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**PROFILE, "sex": "female"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert state(hass, "body_fat").state != before
    assert float(state(hass, "target_weight").state) == 60.7     # 1.7² × 21


async def test_restart_restores_last_measurement(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    inject(hass, weight(74800, True))
    inject(hass, frame((550 << 16) | 7, 0xA6))
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(state(hass, "weight").state) == 74.8
    assert float(state(hass, "impedance").state) == 550


async def test_bluetooth_discovery_flow(hass: HomeAssistant) -> None:
    await async_setup_component(hass, "bluetooth", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info(weight(1000, False)))
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "profile"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], PROFILE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ADDR
    assert result["options"]["height"] == 170


async def test_user_flow_no_devices(hass: HomeAssistant) -> None:
    await async_setup_component(hass, "bluetooth", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_flow_picks_discovered(hass: HomeAssistant) -> None:
    await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()
    inject(hass, weight(1000, False))
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()      # discovery may already run
    for f in flows:
        hass.config_entries.flow.async_abort(f["flow_id"])
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDR})
    assert result["step_id"] == "profile"


def test_age_on() -> None:
    from datetime import date
    from custom_components.cm3hm import age_on
    assert age_on(1990, "5", date(2026, 4, 30)) == 35
    assert age_on(1990, "5", date(2026, 5, 1)) == 36
    assert age_on(1990, None, date(2026, 6, 30)) == 35     # no month: 1 July
    assert age_on(1990, None, date(2026, 7, 1)) == 36
    assert age_on(None, "5", date(2026, 7, 1)) is None


async def test_migrate_birthdate(hass: HomeAssistant) -> None:
    """Entries from 1.0.0 stored a full date; it becomes year + month."""
    entry = await setup_entry(
        hass, {"height": 170, "birthdate": "1990-05-21", "sex": "male"}, minor_version=1)
    assert entry.minor_version == 2
    assert dict(entry.options) == {"height": 170, "birth_year": 1990,
                                   "birth_month": "5", "sex": "male"}


async def test_options_validation(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"height": 170, "birth_month": "3"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"birth_year": "year_required"}
    next_year = dt_util.now().year + 1
    with pytest.raises(InvalidData):          # selector max is the current year
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"height": 170, "birth_year": next_year})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"height": 170, "birth_year": 1985.0, "sex": "female"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {"height": 170, "birth_year": 1985, "sex": "female"}
