"""Growatt cloud telemetry with expanded PV and Energy support."""

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import PasswordClient, TokenClient
from .const import AUTH_MODBUS, AUTH_TOKEN
from .coordinator import GrowattCoordinator
from .modbus import ModbusClient

PLATFORMS = [Platform.SENSOR]


async def async_setup(hass, config):
    """Serve the bundled Lovelace card from the local HA instance."""
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                "/growatt_cloud_plus/growatt-solar-card.js",
                str(Path(__file__).parent / "www" / "growatt-solar-card.js"),
                cache_headers=False,
            ),
        ]
    )
    return True


def make_client(hass, data):
    """Build a cloud client without exposing credentials in URLs or logs."""
    if data["auth_type"] == AUTH_MODBUS:
        return ModbusClient(
            data["host"],
            data["port"],
            data["unit_id"],
            data["plant_id"],
            data["plant_name"],
            slow_bridge=data["hardware"] == "shine",
        )
    if data["auth_type"] == AUTH_TOKEN:
        return TokenClient(async_get_clientsession(hass), data["region"], data["token"])
    return PasswordClient(
        async_create_clientsession(hass, auto_cleanup=False, connector_owner=False),
        data["region"],
        data["username"],
        data["password"],
    )


async def async_setup_entry(hass, entry):
    client = make_client(hass, entry.data)
    coordinator = GrowattCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.close()
        raise
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await client.close()
        raise
    return True


async def _async_options_updated(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.client.close()
    return unload_ok
