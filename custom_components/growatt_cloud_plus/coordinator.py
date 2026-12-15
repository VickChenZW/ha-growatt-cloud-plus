"""One polling coordinator per plant; all entities share its cached data."""

import logging
from datetime import UTC, datetime, timedelta

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import GrowattError, InvalidAuth, RateLimited
from .const import AUTH_MODBUS, DEFAULT_INTERVAL, MODBUS_INTERVALS, NAME
from .data import normalize, normalize_plant

_LOGGER = logging.getLogger(__name__)


class GrowattCoordinator(DataUpdateCoordinator):
    """Refresh devices hourly and telemetry at most once per configured interval."""

    def __init__(self, hass, entry, client):
        self.client = client
        self.plant_id = str(entry.data["plant_id"])
        self.region = entry.data["region"]
        self.zone = entry.data.get(
            "timezone", "GMT+8" if self.region == "china" else ""
        )
        self.devices: list[dict] = []
        self._discovery_at = datetime.min.replace(tzinfo=UTC)
        local = entry.data["auth_type"] == AUTH_MODBUS
        default = (
            MODBUS_INTERVALS[entry.data["hardware"]] if local else DEFAULT_INTERVAL
        )
        interval = max(
            5 if local else DEFAULT_INTERVAL,
            entry.options.get("scan_interval", default),
        )
        super().__init__(
            hass,
            _LOGGER,
            name=NAME,
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
        )

    async def _async_update_data(self):
        try:
            now = datetime.now(UTC)
            if now >= self._discovery_at:
                self.devices = await self.client.devices(self.plant_id)
                self._discovery_at = now + timedelta(hours=1)
            errors = {}
            try:
                plant = await self.client.plant_data(self.plant_id)
            except (InvalidAuth, RateLimited):
                raise
            except GrowattError:
                plant = {}
                errors["plant"] = "unavailable"
            if isinstance(plant.get("timezone"), str):
                self.zone = plant["timezone"]
            device_data = {}
            for device in self.devices:
                serial = device["serial"]
                try:
                    raw = await self.client.realtime(device, self.plant_id)
                    values = normalize(raw, self.zone)
                    if not any(
                        key in values
                        for key in ("ac_power", "pv_power", "energy_total")
                    ):
                        raise GrowattError("No supported telemetry in cloud response")
                    device_data[serial] = {"raw": raw, "values": values}
                except (InvalidAuth, RateLimited):
                    raise
                except GrowattError:
                    errors[serial] = "unavailable_or_unsupported"
            if not device_data and not plant:
                raise UpdateFailed(
                    "No supported inverter telemetry; check device family and cloud availability"
                )
            return {
                "plant": {"raw": plant, "values": normalize_plant(plant, self.zone)},
                "devices": device_data,
                "errors": errors,
            }
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed("Growatt credentials were rejected") from err
        except RateLimited as err:
            raise UpdateFailed(
                "Growatt rate limit; waiting before retry", retry_after=err.retry_after
            ) from err
        except GrowattError as err:
            raise UpdateFailed("Growatt data source is unavailable") from err
