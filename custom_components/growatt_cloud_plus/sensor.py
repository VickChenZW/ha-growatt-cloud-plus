"""Expanded PV, AC, energy, and optional unclassified cloud field sensors."""

import re
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import AUTH_MODBUS, DOMAIN
from .data import lifetime_value, number

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class Description(SensorEntityDescription):
    lifetime: bool = False
    raw: bool = False


def descriptions():
    """Known units and state classes only; no units guessed for unknown fields."""
    specs = []

    def add(
        key,
        name,
        unit=None,
        cls=None,
        *,
        energy=False,
        lifetime=False,
        diagnostic=False,
        enabled=True,
    ):
        state_class = None
        if energy:
            state_class = (
                SensorStateClass.TOTAL_INCREASING
                if lifetime
                else SensorStateClass.TOTAL
            )
        elif unit is not None:
            state_class = SensorStateClass.MEASUREMENT
        specs.append(
            Description(
                key=key,
                name=name,
                native_unit_of_measurement=unit,
                device_class=cls,
                state_class=state_class,
                lifetime=lifetime,
                suggested_display_precision=2 if unit else None,
                entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
                entity_registry_enabled_default=enabled,
            )
        )

    for key, name in (("ac_power", "AC power"), ("pv_power", "PV total power")):
        add(key, name, "W", SensorDeviceClass.POWER)
    for key, name, lifetime in (
        ("energy_today", "Energy today", False),
        ("energy_total", "Total generation", True),
        ("pv_energy_total", "PV total energy", True),
    ):
        add(key, name, "kWh", SensorDeviceClass.ENERGY, energy=True, lifetime=lifetime)
    for n in range(1, 11):
        for suffix, unit, cls in (
            ("voltage", "V", SensorDeviceClass.VOLTAGE),
            ("current", "A", SensorDeviceClass.CURRENT),
            ("power", "W", SensorDeviceClass.POWER),
        ):
            add(f"pv{n}_{suffix}", f"PV{n} {suffix}", unit, cls, enabled=n <= 3)
        for suffix, name, lifetime in (
            ("today", "energy today", False),
            ("total", "total energy", True),
        ):
            add(
                f"pv{n}_energy_{suffix}",
                f"PV{n} {name}",
                "kWh",
                SensorDeviceClass.ENERGY,
                energy=True,
                lifetime=lifetime,
                enabled=n <= 3,
            )
    for phase in "rst":
        for suffix, unit, cls in (
            ("voltage", "V", SensorDeviceClass.VOLTAGE),
            ("current", "A", SensorDeviceClass.CURRENT),
            ("power", "W", SensorDeviceClass.POWER),
        ):
            add(f"ac_{phase}_{suffix}", f"AC {phase.upper()} {suffix}", unit, cls)
    for phase in "rst":
        add(
            f"ac_{phase}_apparent_power",
            f"AC {phase.upper()} apparent power",
            "VA",
            SensorDeviceClass.APPARENT_POWER,
        )
    for phase in ("rs", "st", "tr"):
        add(
            f"ac_{phase}_voltage",
            f"AC {phase.upper()} line voltage",
            "V",
            SensorDeviceClass.VOLTAGE,
        )
    add("frequency", "Grid frequency", "Hz", SensorDeviceClass.FREQUENCY)
    add("power_factor", "Power factor")
    for key in (
        "temperature",
        "temperature_2",
        "temperature_3",
        "temperature_4",
        "temperature_5",
        "ipm_temperature",
    ):
        add(
            key, key.replace("_", " ").capitalize(), "°C", SensorDeviceClass.TEMPERATURE
        )
    for key in ("bus_positive_voltage", "bus_negative_voltage"):
        add(key, key.replace("_", " ").capitalize(), "V", SensorDeviceClass.VOLTAGE)
    # The runtime field's unit has not been confirmed; expose it without a unit.
    add("runtime", "Runtime (raw)", diagnostic=True)
    for n in range(1, 17):
        add(
            f"string{n}_voltage",
            f"String {n} voltage",
            "V",
            SensorDeviceClass.VOLTAGE,
            enabled=False,
        )
        add(
            f"string{n}_current",
            f"String {n} current",
            "A",
            SensorDeviceClass.CURRENT,
            enabled=False,
        )
    add(
        "updated",
        "Cloud data timestamp",
        cls=SensorDeviceClass.TIMESTAMP,
        diagnostic=True,
    )
    add("status", "Inverter status", diagnostic=True)
    for key in (
        "faultCode1",
        "faultCode2",
        "faultValue",
        "faultType",
        "warnCode",
        "warnBit",
        "warningValue1",
        "warningValue2",
        "warningValue3",
        "pidFaultCode",
    ):
        add(key, key, diagnostic=True)
    return specs


DESCRIPTIONS = descriptions()
PLANT_DESCRIPTIONS = [
    Description(
        key=key,
        name=name,
        native_unit_of_measurement="kWh",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING
        if key == "total_energy"
        else SensorStateClass.TOTAL,
        lifetime=key == "total_energy",
    )
    for key, name in (
        ("today_energy", "Energy today"),
        ("monthly_energy", "Energy this month"),
        ("yearly_energy", "Energy this year"),
        ("total_energy", "Total generation"),
    )
] + [
    Description(
        key="current_power",
        name="Current power",
        native_unit_of_measurement="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    Description(
        key="updated",
        name="Cloud data timestamp",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
]


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    added = set()

    @callback
    def discover():
        entities = []
        plant = (coordinator.data or {}).get("plant", {}).get("values", {})
        for desc in PLANT_DESCRIPTIONS:
            if plant.get(desc.key) is not None and (None, desc.key) not in added:
                added.add((None, desc.key))
                entities.append(GrowattSensor(coordinator, entry, None, desc))
        for device in coordinator.devices:
            serial = device["serial"]
            block = (coordinator.data or {}).get("devices", {}).get(serial)
            if not block:
                continue
            for desc in DESCRIPTIONS:
                if desc.key not in block["values"] or block["values"][desc.key] is None:
                    continue
                if (serial, desc.key) not in added:
                    added.add((serial, desc.key))
                    entities.append(GrowattSensor(coordinator, entry, device, desc))
            if entry.options.get("extra_sensors", False):
                for key, value in block["raw"].items():
                    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
                        continue
                    if (
                        not isinstance(value, (str, int, float, bool))
                        or len(str(value)) > 200
                    ):
                        continue
                    raw_key = "raw_" + key
                    if (serial, raw_key) not in added:
                        added.add((serial, raw_key))
                        entities.append(
                            GrowattSensor(
                                coordinator,
                                entry,
                                device,
                                Description(
                                    key=raw_key,
                                    name=f"Raw {key}",
                                    raw=True,
                                    entity_category=EntityCategory.DIAGNOSTIC,
                                    entity_registry_enabled_default=False,
                                ),
                            )
                        )
        if entities:
            async_add_entities(entities)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))


class GrowattSensor(CoordinatorEntity, RestoreSensor):
    """A cached cloud reading, linked to one stable physical device serial."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, device, description):
        super().__init__(coordinator)
        self.entity_description = description
        self._serial = device["serial"] if device else None
        self._counter = None
        region = entry.data["region"]
        plant_key = f"{region}_plant_{coordinator.plant_id}"
        self._attr_unique_id = (
            f"{plant_key}_{self._serial or 'overview'}_{description.key}"
        )
        if device:
            local = entry.data["auth_type"] == AUTH_MODBUS
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{region}_{self._serial}")},
                name=device.get("name") or f"Growatt {self._serial}",
                manufacturer="Growatt",
                model=str(
                    device.get("model") or device.get("deviceType") or "Cloud inverter"
                ),
                serial_number=None if local else self._serial,
                via_device=None if local else (DOMAIN, plant_key),
            )
        else:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, plant_key)},
                name=entry.title,
                manufacturer="Growatt",
                model="Solar plant",
            )

    def _block(self):
        data = self.coordinator.data or {}
        return (
            data.get("plant", {})
            if self._serial is None
            else data.get("devices", {}).get(self._serial, {})
        )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.entity_description.lifetime:
            if (last := await self.async_get_last_sensor_data()) is not None:
                self._counter = number(last.native_value)
            self.async_write_ha_state()

    @property
    def available(self):
        if not super().available:
            return False
        block = self._block()
        if not block:
            return False
        values = block["raw"] if self.entity_description.raw else block["values"]
        key = (
            self.entity_description.key.removeprefix("raw_")
            if self.entity_description.raw
            else self.entity_description.key
        )
        return key in values and values[key] is not None

    @property
    def native_value(self):
        block = self._block()
        desc = self.entity_description
        if desc.raw:
            value = block.get("raw", {}).get(desc.key.removeprefix("raw_"))
            # Unclassified values have no state_class and do not enter statistics.
            if isinstance(value, bool):
                return str(value).lower()
            if isinstance(value, (float, int)) and number(value) is None:
                return None
            return str(value) if value is not None else None
        value = block.get("values", {}).get(desc.key)
        if desc.lifetime:
            result = lifetime_value(value, self._counter)
            if result is not None:
                self._counter = result
            return result
        if isinstance(value, datetime):
            return value
        return str(value) if desc.key == "status" and value is not None else value

    @property
    def extra_state_attributes(self):
        if self.entity_description.lifetime:
            raw = self._block().get("values", {}).get(self.entity_description.key)
            return {
                "cloud_raw_value": raw,
                "counter_drop_ignored": raw is not None
                and self._counter is not None
                and raw < self._counter,
            }
        return None
