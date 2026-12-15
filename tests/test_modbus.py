"""Verify local FC04 polling and decoding against a simulated TCP inverter."""

import asyncio
import struct

import pytest

from custom_components.growatt_cloud_plus.api import GrowattError
from custom_components.growatt_cloud_plus.data import normalize
from custom_components.growatt_cloud_plus.modbus import ModbusClient


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_local_tcp_poll(stale):
    requests = []
    disconnected = asyncio.Event()
    regs = {
        0: 1,
        2: 10217,
        3: 4154,
        4: 14,
        6: 5815,
        7: 2524,
        8: 13,
        10: 3281,
        36: 10064,
        37: 4997,
        38: 2247,
        41: 3595,
        54: 69,
        55: 1,
        56: 4464,
        93: 0xFFF6,
        112: 3,
    }

    async def serve(reader, writer):
        try:
            while request := await reader.read(12):
                request += await reader.readexactly(12 - len(request))
                tid, protocol, length, unit, function, address, count = struct.unpack(
                    ">HHHBBHH", request
                )
                assert (protocol, length, unit, function) == (0, 6, 7, 4)
                assert count <= 25
                requests.append(address)
                if address == 59:
                    payload = bytes((0x84, 2))
                else:
                    values = [regs.get(i, 0) for i in range(address, address + count)]
                    payload = bytes((4, count * 2)) + struct.pack(f">{count}H", *values)
                writer.write(
                    struct.pack(">HHHB", tid - int(stale), 0, len(payload) + 1, unit)
                    + payload
                )
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
            disconnected.set()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        client = ModbusClient("127.0.0.1", port, 7, "fixture", "Fixture")
        client.delay = 0
        if stale:
            with pytest.raises(GrowattError, match="response header"):
                await client.realtime({}, "fixture")
            assert requests == [0]
        else:
            data = normalize(await client.realtime({}, "fixture"))
            assert requests == [0, 35, 59, 93, 105]
            assert data["pv1_voltage"] == 415.4
            assert data["pv1_power"] == 581.5
            assert data["pv2_current"] == 1.3
            assert data["pv3_power"] == 0
            assert data["ac_power"] == 1006.4
            assert data["energy_total"] == 7000
            assert data["ac_r_apparent_power"] == 359.5
            assert "ac_r_power" not in data
            assert data["temperature"] == -1
            assert "pv1_energy_total" not in data
        await asyncio.wait_for(disconnected.wait(), timeout=2)
