"""Read-only Growatt cloud transports."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial

import aiohttp
import growattServer
import requests

from .const import REGIONS
from .data import deduplicate, first, unwrap_detail


class GrowattError(Exception):
    """Cloud response is unavailable or unsupported."""


class InvalidAuth(GrowattError):
    """Credentials were rejected."""


class RateLimited(GrowattError):
    """Stop requests until the cooldown expires."""


class TokenClient:
    """Use the official token header, with redirects disabled to protect credentials."""

    def __init__(self, session: aiohttp.ClientSession, region: str, token: str):
        self.session = session
        self.base = REGIONS[region] + "v1/"
        self._token = token
        self._cooldown = datetime.min.replace(tzinfo=UTC)

    async def request(
        self, path: str, params: dict | None = None, *, post: bool = False
    ):
        if datetime.now(UTC) < self._cooldown:
            raise RateLimited("Cloud cooldown is active")
        try:
            async with self.session.request(
                "POST" if post else "GET",
                self.base + path,
                headers={"token": self._token},
                params=None if post else params,
                data=params if post else None,
                timeout=aiohttp.ClientTimeout(total=30),
                allow_redirects=False,
            ) as response:
                if response.status in (429, 507):
                    self._cooldown = datetime.now(UTC) + timedelta(hours=1)
                    raise RateLimited("Cloud request limit reached")
                if response.status in (401, 403):
                    raise InvalidAuth("Token was rejected")
                if response.status != 200:
                    raise GrowattError(f"Cloud HTTP status {response.status}")
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError) as err:
            raise GrowattError("Cloud connection or JSON response failed") from err
        if not isinstance(payload, dict):
            raise GrowattError("Invalid cloud response structure")
        code = str(payload.get("error_code", "missing"))
        if code in ("10011", "10012"):
            raise InvalidAuth(f"Token permission error {code}")
        if code != "0":
            # Server messages can contain identifiers; do not log response bodies.
            raise GrowattError(f"Cloud API error {code}")
        return payload.get("data")

    async def _pages(self, path: str, key: str, params: dict | None = None) -> list:
        result = []
        for page in range(1, 101):
            data = await self.request(
                path, {**(params or {}), "page": page, "perpage": 100}
            )
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                raise GrowattError("Invalid cloud list response")
            items = data[key]
            result.extend(items)
            count = data.get("count")
            # Some Growatt servers count physical devices but return duplicate types.
            if (
                not items
                or len(items) < 100
                or (isinstance(count, int) and len(result) >= count)
            ):
                return result
        raise GrowattError("Cloud pagination limit reached")

    async def plants(self) -> list[dict]:
        return await self._pages("plant/list", "plants")

    async def devices(self, plant_id: str) -> list[dict]:
        return deduplicate(
            await self._pages("device/list", "devices", {"plant_id": plant_id})
        )

    async def plant_data(self, plant_id: str) -> dict:
        result = await self.request("plant/data", {"plant_id": plant_id})
        if not isinstance(result, dict):
            raise GrowattError("Invalid plant data")
        return result

    async def realtime(self, device: dict, plant_id: str) -> dict:
        types = {str(t).lower() for t in device["types"]}
        if types & {"7", "min", "tlx"}:
            result = await self.request(
                "device/tlx/tlx_last_data", {"tlx_sn": device["serial"]}, post=True
            )
        elif types & {"5", "sph", "mix"}:
            result = await self.request(
                "device/mix/mix_last_data", {"mix_sn": device["serial"]}, post=True
            )
        elif types & {"1", "4", "inverter", "max"}:
            result = await self.request(
                "device/inverter/last_new_data", {"device_sn": device["serial"]}
            )
        else:
            raise GrowattError("Device family is not supported yet")
        if not isinstance(result, dict) or not result:
            raise GrowattError("Device returned no real-time data")
        return result

    async def close(self):
        """The aiohttp session belongs to Home Assistant."""


class PasswordClient:
    """Run the maintained Classic client in HA's executor and reuse its session."""

    def __init__(self, executor, region: str, username: str, password: str):
        self._executor = executor
        self._username = username
        self._password = password
        self._api = growattServer.GrowattApi(add_random_user_id=True, timeout=30)
        self._api.server_url = REGIONS[region]
        self._user_id: str | None = None
        self._lock = asyncio.Lock()
        self._cooldown = datetime.min.replace(tzinfo=UTC)

    async def _call(self, method, *args):
        async with self._lock:
            if datetime.now(UTC) < self._cooldown:
                raise RateLimited("Cloud cooldown is active")
            try:
                result = await self._executor(partial(method, *args))
                if isinstance(result, dict) and result.get("success") is False:
                    if str(result.get("msg")) == "507":
                        raise growattServer.GrowattRateLimitError(error_code="507")
                    if str(result.get("msg")) == "502":
                        raise InvalidAuth("Credentials or session were rejected")
                    raise GrowattError("Classic API request was rejected")
                return result
            except growattServer.GrowattRateLimitError as err:
                self._cooldown = datetime.now(UTC) + timedelta(hours=1)
                raise RateLimited("Cloud request limit reached") from err
            except (requests.RequestException, ValueError, KeyError, TypeError) as err:
                raise GrowattError("Classic cloud request failed") from err

    async def _login(self):
        if self._user_id is None:
            result = await self._call(self._api.login, self._username, self._password)
            if not isinstance(result, dict) or not result.get("success"):
                raise InvalidAuth("Username or password was rejected")
            if result.get("userId") is None:
                raise GrowattError("Classic login did not return a user ID")
            self._user_id = str(result["userId"])

    async def plants(self) -> list[dict]:
        await self._login()
        result = await self._call(self._api.plant_list, self._user_id)
        plants = result.get("data", []) if isinstance(result, dict) else []
        return [
            {
                **p,
                "plant_id": str(first(p, "plantId", "id", "plant_id")),
                "name": first(p, "plantName", "name") or "Growatt",
            }
            for p in plants
        ]

    async def devices(self, plant_id: str) -> list[dict]:
        await self._login()
        return deduplicate(await self._call(self._api.device_list, plant_id))

    async def plant_data(self, plant_id: str) -> dict:
        await self._login()
        try:
            data = await self._call(self._api.plant_info, plant_id)
        except InvalidAuth:
            self._user_id = None
            await self._login()
            data = await self._call(self._api.plant_info, plant_id)
        # Classic instantaneous-power units vary by endpoint; do not guess.
        return {
            "today_energy": data.get("todayEnergy"),
            "total_energy": data.get("totalEnergy"),
        }

    async def realtime(self, device: dict, plant_id: str) -> dict:
        await self._login()
        types = {str(t).lower() for t in device["types"]}
        if types & {"tlx", "min"}:
            result = await self._call(self._api.tlx_detail, device["serial"])
        elif types & {"mix", "sph"}:
            result = await self._call(self._api.mix_info, device["serial"], plant_id)
        elif types & {"inverter", "max", "1", "4"}:
            result = await self._call(self._api.inverter_detail, device["serial"])
        else:
            raise GrowattError("Classic device family is not supported yet")
        result = unwrap_detail(result)
        if not result:
            raise GrowattError("Device returned no real-time data")
        return result

    async def close(self):
        await self._executor(self._api.session.close)
