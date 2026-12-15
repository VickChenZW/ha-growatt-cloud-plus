"""Pure data conversion. No Home Assistant or network dependency."""

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any


def number(value: Any) -> float | None:
    """Reject missing, boolean, NaN and infinite values instead of inventing zero."""
    if isinstance(value, bool) or value in (None, "", "null", "--"):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def first(data: dict, *keys: str) -> Any:
    """Select the first present nonempty alias, preserving zero."""
    for key in keys:
        if key in data and data[key] not in (None, "", "null", "--"):
            return data[key]
    return None


def timestamp(value: Any, zone: str = "GMT+8") -> datetime | None:
    """Interpret Growatt's naive timestamps in the plant's UTC offset."""
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    if result.tzinfo is None:
        match = re.fullmatch(r"(?:GMT|UTC)?([+-])(\d{1,2})(?::(\d{2}))?", zone)
        if not match:
            return None
        offset = int(match[2]) * 60 + int(match[3] or 0)
        offset *= 1 if match[1] == "+" else -1
        if abs(offset) >= 24 * 60:
            return None
        result = result.replace(tzinfo=timezone(timedelta(minutes=offset)))
    return result


def deduplicate(devices: list[dict]) -> list[dict]:
    """Group type 1/4 duplicate records by serial, preserving all device types."""
    result: dict[str, dict] = {}
    for device in devices:
        if not isinstance(device, dict):
            continue
        serial = first(device, "device_sn", "deviceSn", "serialNum")
        if not serial:
            continue
        serial = str(serial)
        item = result.setdefault(serial, {**device, "serial": serial, "types": []})
        kind = first(device, "type", "deviceType")
        if kind is not None and kind not in item["types"]:
            item["types"].append(kind)
    return list(result.values())


def unwrap_detail(payload: Any) -> dict:
    """Unwrap documented Classic detail response wrappers, not arbitrary nesting."""
    if not isinstance(payload, dict):
        return {}
    for key in (
        "data",
        "tlxDetailData",
        "invDetailData",
        "mixDetail",
        "storageDetailBean",
    ):
        if isinstance(payload.get(key), dict):
            return unwrap_detail(payload[key])
    return payload


def normalize(raw: dict, zone: str = "GMT+8") -> dict:
    """Map real-time fields only; never overlay zero-valued basic-info placeholders."""
    aliases = {
        "ac_power": ("pac",),
        "pv_power": ("ppv",),
        "energy_today": ("powerToday", "eacToday", "eToday"),
        "energy_total": ("powerTotal", "eacTotal", "eTotal"),
        "pv_energy_total": ("epvTotal",),
        "frequency": ("fac",),
        "power_factor": ("pf",),
        "temperature": ("temperature",),
        "temperature_2": ("temperature2",),
        "temperature_3": ("temperature3",),
        "temperature_4": ("temperature4",),
        "temperature_5": ("temperature5",),
        "ipm_temperature": ("ipmTemperature",),
        "bus_positive_voltage": ("pBusVoltage",),
        "bus_negative_voltage": ("nBusVoltage",),
        "runtime": ("timeTotal",),
    }
    for n in range(1, 11):
        for suffix, key in (("voltage", "vpv"), ("current", "ipv"), ("power", "ppv")):
            aliases[f"pv{n}_{suffix}"] = (f"{key}{n}",)
        aliases[f"pv{n}_energy_today"] = (f"epv{n}Today",)
        aliases[f"pv{n}_energy_total"] = (f"epv{n}Total",)
    for phase in "rst":
        for suffix, prefix in (
            ("voltage", "vac"),
            ("current", "iac"),
            ("power", "pac"),
        ):
            aliases[f"ac_{phase}_{suffix}"] = (prefix + phase,)
        aliases[f"ac_{phase}_apparent_power"] = ("sac" + phase,)
    for phase, key in (("rs", "vacRs"), ("st", "vacSt"), ("tr", "vacTr")):
        aliases[f"ac_{phase}_voltage"] = (key,)
    for n in range(1, 17):
        aliases[f"string{n}_voltage"] = (f"vString{n}",)
        aliases[f"string{n}_current"] = (f"currentString{n}",)
    result = {}
    for key, source in aliases.items():
        # Energy counters cannot be negative. Keep signed instantaneous power.
        if (value := number(first(raw, *source))) is not None and (
            "energy" not in key or value >= 0
        ):
            result[key] = value
    result["status"] = first(raw, "statusText", "status")
    result["updated"] = timestamp(first(raw, "time", "lastUpdateTimeText"), zone)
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
        if (value := number(raw.get(key))) is not None:
            result[key] = value
    return result


def normalize_plant(raw: dict, zone: str) -> dict:
    """Keep plant totals separate from inverter totals and convert kW to W."""
    result = {}
    for key in ("today_energy", "monthly_energy", "yearly_energy", "total_energy"):
        if (value := number(raw.get(key))) is not None and value >= 0:
            result[key] = value
    if (power := number(raw.get("current_power"))) is not None:
        result["current_power"] = power * 1000
    result["updated"] = timestamp(raw.get("last_update_time"), zone)
    return result


def lifetime_value(candidate: Any, previous: float | None) -> float | None:
    """Keep lifetime counters monotonic across cloud zero/drop glitches."""
    value = number(candidate)
    if value is None or value < 0:
        return None
    if previous is not None and value < previous:
        return previous
    return value
