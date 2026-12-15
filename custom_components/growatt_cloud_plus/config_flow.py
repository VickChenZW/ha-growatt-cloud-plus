"""Configure cloud authentication and choose a plant."""

import ipaddress
import re

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import make_client
from .api import GrowattError, InvalidAuth, RateLimited
from .const import (
    AUTH_MODBUS,
    AUTH_PASSWORD,
    AUTH_TOKEN,
    DEFAULT_INTERVAL,
    DOMAIN,
    MODBUS_INTERVALS,
    REGIONS,
)


def network_host(value):
    """Accept a host name or address, including IPv6, without a URL or port."""
    host = value.strip().lower()
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        if (
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.?", host)
            or ".." in host
        ):
            raise vol.Invalid("Enter a host name or IP address") from None
        return host.rstrip(".")


def modbus_schema(old):
    host = (
        vol.Required("host", default=old["host"])
        if "host" in old
        else vol.Required("host")
    )
    return vol.Schema(
        {
            vol.Required(
                "plant_name", default=old.get("plant_name", "Growatt Modbus")
            ): vol.All(str, str.strip, vol.Length(min=1, max=64)),
            host: vol.All(str, network_host),
            vol.Required("port", default=old.get("port", 502)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
            vol.Required("unit_id", default=old.get("unit_id", 1)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=254)
            ),
            vol.Required("hardware", default=old.get("hardware", "shine")): vol.In(
                {"shine": "ShineWiFi-X / ShineLan", "gateway": "RS485 → Modbus TCP"}
            ),
        }
    )


def credentials_schema(mode, region="china", username=""):
    fields = {vol.Required("region", default=region): vol.In(REGIONS)}
    secret = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
    if mode == AUTH_TOKEN:
        fields[vol.Required("token")] = secret
    else:
        fields[vol.Required("username", default=username)] = str
        fields[vol.Required("password")] = secret
    return vol.Schema(fields)


class GrowattFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(
            step_id="user", menu_options=["token", "password", "modbus"]
        )

    async def async_step_token(self, user_input=None):
        return await self._credentials("token", AUTH_TOKEN, user_input)

    async def async_step_password(self, user_input=None):
        return await self._credentials("password", AUTH_PASSWORD, user_input)

    async def async_step_modbus(self, user_input=None):
        return await self._modbus("modbus", user_input)

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        return await self._credentials(
            "reauth_confirm", entry.data["auth_type"], user_input, entry
        )

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        if entry.data["auth_type"] == AUTH_MODBUS:
            return await self.async_step_reconfigure_modbus(user_input)
        return await self._credentials(
            "reconfigure", entry.data["auth_type"], user_input, entry
        )

    async def async_step_reconfigure_modbus(self, user_input=None):
        return await self._modbus(
            "reconfigure_modbus", user_input, self._get_reconfigure_entry()
        )

    async def _modbus(self, step, user_input, entry=None):
        old = entry.data if entry else {}
        errors = {}
        if user_input is not None:
            endpoint = (user_input["host"], user_input["port"], user_input["unit_id"])
            for configured in self.hass.config_entries.async_entries(DOMAIN):
                if configured is entry or configured.data["auth_type"] != AUTH_MODBUS:
                    continue
                if endpoint == tuple(
                    configured.data[k] for k in ("host", "port", "unit_id")
                ):
                    return self.async_abort(reason="already_configured")
            device_key = (
                old.get("plant_id") or f"{endpoint[0]}:{endpoint[1]}:{endpoint[2]}"
            )
            data = {
                **user_input,
                "auth_type": AUTH_MODBUS,
                "region": "local",
                "plant_id": device_key,
            }
            client = make_client(self.hass, data)
            try:
                device = (await client.devices(device_key))[0]
                await client.realtime(device, device_key)
            except GrowattError:
                errors["base"] = "cannot_connect_modbus"
            else:
                if entry:
                    return self.async_update_reload_and_abort(
                        entry, data_updates=data, title=data["plant_name"]
                    )
                await self.async_set_unique_id(f"modbus_{device_key}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=data["plant_name"], data=data)
            finally:
                await client.close()
        return self.async_show_form(
            step_id=step, data_schema=modbus_schema(old), errors=errors
        )

    async def _credentials(self, step, mode, user_input, entry=None):
        errors = {}
        old = entry.data if entry else {}
        if user_input is not None:
            data = {"auth_type": mode, **user_input}
            if mode == AUTH_TOKEN:
                data["token"] = data["token"].strip()
            client = make_client(self.hass, data)
            try:
                plants = await client.plants()
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except RateLimited:
                errors["base"] = "rate_limited"
            except GrowattError:
                errors["base"] = "cannot_connect"
            else:
                available = {
                    str(item["plant_id"]): item
                    for item in plants
                    if isinstance(item, dict)
                    and item.get("plant_id") not in (None, "", "None")
                }
                if entry:
                    plant = available.get(str(old["plant_id"]))
                    if plant and old["region"] == data["region"]:
                        return self.async_update_reload_and_abort(
                            entry, data_updates=data
                        )
                    errors["base"] = "wrong_plant"
                elif available:
                    self.credentials = data
                    self.plants = available
                    return await self.async_step_plant()
                else:
                    errors["base"] = "no_plants"
            finally:
                await client.close()
        return self.async_show_form(
            step_id=step,
            data_schema=credentials_schema(
                mode, old.get("region", "china"), old.get("username", "")
            ),
            errors=errors,
        )

    async def async_step_plant(self, user_input=None):
        if user_input is not None:
            plant_id = user_input["plant_id"]
            plant = self.plants[plant_id]
            await self.async_set_unique_id(f"{self.credentials['region']}_{plant_id}")
            self._abort_if_unique_id_configured()
            name = plant.get("name") or f"Growatt {plant_id}"
            data = {**self.credentials, "plant_id": plant_id, "plant_name": name}
            if isinstance(plant.get("timezone"), str):
                data["timezone"] = plant["timezone"]
            return self.async_create_entry(title=name, data=data)
        choices = {
            key: f"{plant.get('name') or 'Growatt'} ({key})"
            for key, plant in self.plants.items()
        }
        return self.async_show_form(
            step_id="plant",
            data_schema=vol.Schema(
                {
                    vol.Required("plant_id"): vol.In(choices),
                }
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return GrowattOptions()


class GrowattOptions(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        data = self.config_entry.data
        local = data["auth_type"] == AUTH_MODBUS
        default = MODBUS_INTERVALS[data["hardware"]] if local else DEFAULT_INTERVAL
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "scan_interval",
                        default=options.get("scan_interval", default),
                    ): vol.All(
                        vol.Coerce(int), vol.Range(min=5 if local else 300, max=3600)
                    ),
                    vol.Required(
                        "extra_sensors", default=options.get("extra_sensors", False)
                    ): bool,
                }
            ),
        )
