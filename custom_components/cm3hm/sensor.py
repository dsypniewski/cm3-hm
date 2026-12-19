"""Sensors for the CM3-HM scale."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfMass,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CM3HMConfigEntry, CM3HMScale
from .const import DEVICE_NAME, DOMAIN

M = SensorStateClass.MEASUREMENT


@dataclass(frozen=True, kw_only=True)
class CM3HMSensorDescription(SensorEntityDescription):
    live: bool = False


def _kg(key: str, **kw: Any) -> CM3HMSensorDescription:
    kw.setdefault("suggested_display_precision", 1)
    return CM3HMSensorDescription(
        key=key, translation_key=key, device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS, state_class=M, **kw,
    )


def _pct(key: str, **kw: Any) -> CM3HMSensorDescription:
    return CM3HMSensorDescription(
        key=key, translation_key=key, native_unit_of_measurement=PERCENTAGE,
        state_class=M, suggested_display_precision=1, **kw,
    )


SENSORS: tuple[CM3HMSensorDescription, ...] = (
    _kg("weight_kg", suggested_display_precision=2),
    _kg("live_weight", live=True, entity_registry_enabled_default=False),
    CM3HMSensorDescription(
        key="impedance", translation_key="impedance", native_unit_of_measurement="Ω",
        state_class=M, suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    CM3HMSensorDescription(
        key="heart_rate", translation_key="heart_rate", native_unit_of_measurement="bpm",
        state_class=M, entity_registry_enabled_default=False,
    ),
    CM3HMSensorDescription(
        key="bmi", translation_key="bmi", native_unit_of_measurement="kg/m²",
        state_class=M, suggested_display_precision=1,
    ),
    _pct("body_fat_pct"),
    _pct("muscle_pct"),
    _pct("skeletal_muscle_pct"),
    _pct("subcutaneous_fat_pct"),
    CM3HMSensorDescription(
        key="visceral_fat", translation_key="visceral_fat", state_class=M,
        suggested_display_precision=1,
    ),
    _kg("bone_mass_kg"),
    _pct("water_pct"),
    _pct("protein_pct"),
    CM3HMSensorDescription(
        key="bmr_kcal", translation_key="bmr_kcal", native_unit_of_measurement="kcal",
        state_class=M,
    ),
    CM3HMSensorDescription(
        key="body_age", translation_key="body_age",
        native_unit_of_measurement=UnitOfTime.YEARS, state_class=M,
    ),
    _kg("lean_mass_kg"),
    _kg("target_weight_kg"),
    CM3HMSensorDescription(
        key="obesity_degree_pct", translation_key="obesity_degree_pct",
        native_unit_of_measurement=PERCENTAGE, state_class=M,
    ),
    CM3HMSensorDescription(
        key="timestamp", translation_key="last_measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: CM3HMConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    scale = entry.runtime_data
    async_add_entities(CM3HMSensor(scale, d) for d in SENSORS)


class CM3HMSensor(RestoreSensor):
    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description: CM3HMSensorDescription

    def __init__(self, scale: CM3HMScale, description: CM3HMSensorDescription) -> None:
        self._scale = scale
        self.entity_description = description
        self._attr_unique_id = f"{scale.address}_{description.key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, scale.address)},
            identifiers={(DOMAIN, scale.address)},
            name=f"{DEVICE_NAME} Scale",
            manufacturer="ICOMON",
            model=DEVICE_NAME,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if not self._scale.values and not self.entity_description.live:
            # nothing stored yet (e.g. first start after an upgrade): use last state
            if (last := await self.async_get_last_sensor_data()) is not None:
                self._attr_native_value = last.native_value
        self._update_from_scale()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._scale.signal, self._handle_update)
        )

    def _update_from_scale(self) -> None:
        key = self.entity_description.key
        if self.entity_description.live:
            self._attr_native_value = self._scale.live_weight
            return
        if not self._scale.values:
            return
        value = self._scale.values.get(key)
        if key == "timestamp" and value is not None:
            value = datetime.fromtimestamp(value, tz=timezone.utc)
        self._attr_native_value = value

    @callback
    def _handle_update(self) -> None:
        self._update_from_scale()
        self.async_write_ha_state()
