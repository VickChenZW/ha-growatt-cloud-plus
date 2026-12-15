"""Regression coverage for the duplicate-device and energy counter cases."""

import os
import sys
from pathlib import Path
from types import ModuleType

import aiohttp
import pytest
from aioresponses import aioresponses

# Transport tests also run on platforms where HA Core cannot be installed.
if os.getenv("GROWATT_TRANSPORT_ONLY") == "1":
    package = ModuleType("custom_components.growatt_cloud_plus")
    package.__path__ = [
        str(
            Path(__file__).resolve().parents[1] / "custom_components/growatt_cloud_plus"
        )
    ]
    sys.modules[package.__name__] = package

from custom_components.growatt_cloud_plus.api import (
    InvalidAuth,
    PasswordClient,
    RateLimited,
    TokenClient,
)
from custom_components.growatt_cloud_plus.data import (
    lifetime_value,
    normalize,
    normalize_plant,
)


@pytest.mark.asyncio
async def test_china_duplicate_device_routes_to_inverter_endpoint():
    base = "https://openapi-cn.growatt.com/v1/"
    with aioresponses() as mock:
        mock.get(
            base + "device/list?plant_id=42&page=1&perpage=100",
            payload={
                "error_code": 0,
                "data": {
                    "count": 1,
                    "devices": [
                        {"device_sn": "EXAMPLE", "type": 1},
                        {"device_sn": "EXAMPLE", "type": 4},
                    ],
                },
            },
        )
        mock.get(
            base + "device/inverter/last_new_data?device_sn=EXAMPLE",
            payload={
                "error_code": 0,
                "data": {
                    "vpv1": 415.4,
                    "ipv1": 1.4,
                    "ppv1": 581.5,
                    "vpv3": 0,
                    "pac": 1006.4,
                    "powerTotal": "37.5",
                    "time": "2026-06-15 14:40:11",
                },
            },
        )
        async with aiohttp.ClientSession() as session:
            client = TokenClient(session, "china", "test-token")
            devices = await client.devices("42")
            assert len(devices) == 1
            assert devices[0]["types"] == [1, 4]
            values = normalize(await client.realtime(devices[0], "42"))
    assert values["pv1_voltage"] == 415.4
    assert values["pv1_current"] == 1.4
    assert values["pv1_power"] == 581.5
    assert values["pv3_voltage"] == 0
    assert "pv3_current" not in values
    assert values["energy_total"] == 37.5
    assert values["updated"].isoformat() == "2026-06-15T14:40:11+08:00"


@pytest.mark.asyncio
async def test_api_denial_is_an_auth_error():
    with aioresponses() as mock:
        mock.get(
            "https://openapi-cn.growatt.com/v1/plant/list?page=1&perpage=100",
            payload={"error_code": 10011},
        )
        async with aiohttp.ClientSession() as session:
            with pytest.raises(InvalidAuth):
                await TokenClient(session, "china", "test-token").plants()


@pytest.mark.asyncio
async def test_frequent_access_is_a_rate_limit_not_an_auth_error():
    with aioresponses() as mock:
        mock.get(
            "https://openapi-cn.growatt.com/v1/plant/list?page=1&perpage=100",
            payload={
                "error_code": 10012,
                "error_msg": "error_frequently_access",
                "data": {"count": 1},
            },
        )
        async with aiohttp.ClientSession() as session:
            client = TokenClient(session, "china", "test-token")
            for _ in range(2):
                with pytest.raises(RateLimited) as caught:
                    await client.plants()
                assert 300 <= caught.value.retry_after <= 330
        assert sum(map(len, mock.requests.values())) == 1


def test_plant_units_and_monotonic_energy():
    data = normalize_plant({"current_power": 1.11, "total_energy": "29.7"}, "GMT+8")
    assert data["current_power"] == pytest.approx(1110)
    assert lifetime_value(0, data["total_energy"]) == 29.7
    assert lifetime_value(30, 29.7) == 30
    assert lifetime_value(None, 29.7) is None


@pytest.mark.asyncio
async def test_password_client_discovers_devices_and_reuses_login():
    base = "https://openapi-cn.growatt.com/"
    with aioresponses() as mock:
        mock.post(
            base + "newTwoLoginAPI.do",
            payload={"back": {"success": True, "user": {"id": 42}}},
        )
        mock.get(
            base + "PlantListAPI.do?userId=42",
            payload={
                "back": {"data": [{"plantId": 7, "plantName": "Example"}]},
            },
        )
        mock.get(
            base
            + "newTwoPlantAPI.do?op=getAllDeviceListTwo&plantId=7&pageNum=1&pageSize=1",
            payload={"deviceList": [{"deviceSn": "EXAMPLE", "deviceType": "inverter"}]},
        )
        mock.get(
            base + "newInverterAPI.do?op=getInverterDetailData&inverterId=EXAMPLE",
            payload={"data": {"vpv1": 420, "pac": 800, "eacTotal": 14}},
        )
        async with aiohttp.ClientSession() as session:
            client = PasswordClient(session, "china", "example", "test-password")
            assert (await client.plants())[0]["plant_id"] == "7"
            device = (await client.devices("7"))[0]
            values = normalize(await client.realtime(device, "7"))
        logins = [
            call
            for (method, _), calls in mock.requests.items()
            if method == "POST"
            for call in calls
        ]
        assert len(logins) == 1
        assert logins[0].kwargs["data"]["password"] != "test-password"
        assert logins[0].kwargs["allow_redirects"] is False
    assert values["pv1_voltage"] == 420
    assert values["energy_total"] == 14


@pytest.mark.asyncio
async def test_classic_json_rate_limit_stops_followup_requests():
    with aioresponses() as mock:
        mock.post(
            "https://openapi-cn.growatt.com/newTwoLoginAPI.do",
            payload={
                "back": {"success": False, "msg": 507},
            },
        )
        async with aiohttp.ClientSession() as session:
            client = PasswordClient(session, "china", "example", "test-password")
            for _ in range(2):
                with pytest.raises(RateLimited):
                    await client.plants()
        assert sum(map(len, mock.requests.values())) == 1


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("GROWATT_TRANSPORT_ONLY") == "1", reason="Requires HA Core"
)
async def test_setup_menu_before_credentials(monkeypatch):
    from custom_components.growatt_cloud_plus import config_flow

    def no_client(*args):
        pytest.fail(
            "The first menu and empty credentials form must not create a cloud client"
        )

    monkeypatch.setattr(config_flow, "make_client", no_client)
    flow = config_flow.GrowattFlow()
    flow.flow_id = "test-flow"
    flow.context = {"source": "user"}
    menu = await flow.async_step_user()
    assert menu["menu_options"] == ["token", "password", "modbus"]
    assert (await flow.async_step_token())["type"] == "form"
    assert (await flow.async_step_password())["type"] == "form"
    assert (await flow.async_step_modbus())["type"] == "form"


@pytest.mark.skipif(
    os.getenv("GROWATT_TRANSPORT_ONLY") == "1", reason="Requires HA Core"
)
def test_ha_energy_metadata_and_config_flow():
    from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

    from custom_components.growatt_cloud_plus.config_flow import credentials_schema
    from custom_components.growatt_cloud_plus.sensor import (
        DESCRIPTIONS,
        PLANT_DESCRIPTIONS,
    )

    assert credentials_schema("token")({"token": "example"})["region"] == "china"
    assert credentials_schema("password")(
        {"username": "example", "password": "example"}
    )
    for specs, key in [
        (DESCRIPTIONS, "energy_total"),
        (PLANT_DESCRIPTIONS, "total_energy"),
    ]:
        spec = next(spec for spec in specs if spec.key == key)
        assert spec.device_class == SensorDeviceClass.ENERGY
        assert spec.state_class == SensorStateClass.TOTAL_INCREASING
        assert spec.native_unit_of_measurement == "kWh"
