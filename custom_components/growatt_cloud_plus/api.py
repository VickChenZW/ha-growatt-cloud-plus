"""Read-only Growatt cloud transports."""

import asyncio
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta

import aiohttp

from .const import REGIONS
from .data import deduplicate, first, unwrap_detail


class GrowattError(Exception):
    """Cloud response is unavailable or unsupported."""


class InvalidAuth(GrowattError):
    """Credentials were rejected."""


class RateLimited(GrowattError):
    """Stop requests until the cooldown expires."""

    def __init__(self, message: str, retry_after: int = 3600):
        super().__init__(message)
        self.retry_after = retry_after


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
        remaining = (self._cooldown - datetime.now(UTC)).total_seconds()
        if remaining > 0:
            raise RateLimited(
                "Cloud cooldown is active", retry_after=int(remaining) + 1
            )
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
        if code == "10012":
            # Growatt returns frequent-access errors in HTTP 200 responses.
            retry_after = 330
            self._cooldown = datetime.now(UTC) + timedelta(seconds=retry_after)
            raise RateLimited("Growatt reports frequent access (10012)", retry_after)
        if code == "10011":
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
    """Use the Classic ShinePhone protocol with an isolated cookie session."""

    def __init__(
        self, session: aiohttp.ClientSession, region: str, username: str, password: str
    ):
        self.session = session
        self.base = REGIONS[region]
        self._username = username
        digest = hashlib.md5(password.encode(), usedforsecurity=False).hexdigest()
        # The Classic wire protocol remaps zero in each byte's high nibble.
        self._password = "".join(
            "c" if i % 2 == 0 and char == "0" else char for i, char in enumerate(digest)
        )
        self._user_id: str | None = None
        self._login_lock = asyncio.Lock()
        self._cooldown = datetime.min.replace(tzinfo=UTC)
        self._agent = (
            f"Dalvik/2.1.0 (Linux; U; Android 12) - {secrets.randbelow(100000):05}"
        )

    def _rate_limit(self):
        self._cooldown = datetime.now(UTC) + timedelta(hours=1)
        raise RateLimited("Cloud request limit reached")

    async def _request(self, path, *, params=None, form=None):
        if datetime.now(UTC) < self._cooldown:
            raise RateLimited("Cloud cooldown is active")
        try:
            async with self.session.request(
                "POST" if form is not None else "GET",
                self.base + path,
                params=params,
                data=form,
                headers={"User-Agent": self._agent},
                timeout=aiohttp.ClientTimeout(total=30),
                allow_redirects=False,
            ) as response:
                if response.status in (429, 507):
                    self._rate_limit()
                if response.status in (401, 403):
                    raise InvalidAuth("Classic session or credentials were rejected")
                if response.status != 200:
                    raise GrowattError(f"Classic HTTP status {response.status}")
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise GrowattError(
                "Classic cloud connection or JSON response failed"
            ) from err
        if not isinstance(payload, dict):
            raise GrowattError("Invalid Classic cloud response")
        result = payload.get("back", payload)
        if not isinstance(result, dict):
            raise GrowattError("Invalid Classic result")
        if result.get("success") is False:
            if str(result.get("msg")) == "507":
                self._rate_limit()
            if str(result.get("msg")) == "502":
                raise InvalidAuth("Classic session or credentials were rejected")
            raise GrowattError("Classic API request was rejected")
        return result

    async def _login(self):
        async with self._login_lock:
            if self._user_id is not None:
                return
            result = await self._request(
                "newTwoLoginAPI.do",
                form={"userName": self._username, "password": self._password},
            )
            if not result.get("success"):
                raise InvalidAuth("Username or password was rejected")
            user = result.get("user")
            user_id = user.get("id") if isinstance(user, dict) else result.get("userId")
            if user_id is None:
                raise GrowattError("Classic login did not return a user ID")
            self._user_id = str(user_id)

    async def plants(self) -> list[dict]:
        await self._login()
        result = await self._request(
            "PlantListAPI.do", params={"userId": self._user_id}
        )
        plants = result.get("data", [])
        if not isinstance(plants, list):
            raise GrowattError("Invalid Classic plant list")
        return [
            {
                **p,
                "plant_id": str(first(p, "plantId", "id", "plant_id")),
                "name": first(p, "plantName", "name") or "Growatt",
            }
            for p in plants
            if isinstance(p, dict)
        ]

    async def devices(self, plant_id: str) -> list[dict]:
        result = await self._plant_info(plant_id)
        devices = result.get("deviceList")
        if not devices:
            result = await self._request(
                "newTwoPlantAPI.do",
                params={"op": "getAllDeviceList", "plantId": plant_id, "language": 1},
            )
            devices = result.get("deviceList", [])
        if not isinstance(devices, list):
            raise GrowattError("Invalid Classic device list")
        return deduplicate(devices)

    async def _plant_info(self, plant_id):
        await self._login()
        params = {
            "op": "getAllDeviceListTwo",
            "plantId": plant_id,
            "pageNum": 1,
            "pageSize": 1,
        }
        try:
            return await self._request("newTwoPlantAPI.do", params=params)
        except InvalidAuth:
            self._user_id = None
            await self._login()
            return await self._request("newTwoPlantAPI.do", params=params)

    async def plant_data(self, plant_id: str) -> dict:
        data = await self._plant_info(plant_id)
        # Classic instantaneous-power units vary by endpoint; do not guess.
        return {
            "today_energy": data.get("todayEnergy"),
            "total_energy": data.get("totalEnergy"),
        }

    async def realtime(self, device: dict, plant_id: str) -> dict:
        await self._login()
        types = {str(t).lower() for t in device["types"]}
        serial = device["serial"]
        if types & {"tlx", "min"}:
            result = await self._request(
                "newTlxApi.do", params={"op": "getTlxDetailData", "id": serial}
            )
        elif types & {"mix", "sph"}:
            result = (
                await self._request(
                    "newMixApi.do",
                    params={"op": "getMixInfo", "mixId": serial, "plantId": plant_id},
                )
            ).get("obj")
        elif types & {"inverter", "max", "1", "4"}:
            result = await self._request(
                "newInverterAPI.do",
                params={"op": "getInverterDetailData", "inverterId": serial},
            )
        else:
            raise GrowattError("Classic device family is not supported yet")
        result = unwrap_detail(result)
        if not result:
            raise GrowattError("Device returned no real-time data")
        return result

    async def close(self):
        """Release the private session without closing HA's shared connector."""
        self.session.detach()
