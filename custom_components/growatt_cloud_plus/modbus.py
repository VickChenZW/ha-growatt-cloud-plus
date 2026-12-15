"""Read-only MOD TL3-X telemetry over a local Modbus TCP connection.

Register addresses and units are adapted from 0xAHA/Growatt_ModbusTCP's
MOD_6000_15000TL3_X profile (MIT). See the bundled upstream copyright notice.
"""

import asyncio
import struct
from datetime import UTC, datetime

from .api import GrowattError


class UnsupportedBlock(GrowattError):
    """The inverter does not implement a register block."""


def decode_registers(words: dict[int, int]) -> dict:
    """Convert MOD TL3-X words into the same telemetry keys as the cloud."""
    raw = {"time": datetime.now(UTC).isoformat()}

    def add(key, address, divisor, *, wide=False, signed=False):
        width = 2 if wide else 1
        values = [words.get(address + offset) for offset in range(width)]
        if None in values or all(value == 0xFFFF for value in values):
            return
        value = values[0] << 16 | values[1] if wide else values[0]
        bits = 16 * width
        if signed and value & (1 << (bits - 1)):
            value -= 1 << bits
        raw[key] = value / divisor

    if (status := words.get(0)) is not None and status != 0xFFFF:
        raw["statusText"] = {0: "Waiting", 1: "Normal", 3: "Fault"}.get(
            status, str(status)
        )
    add("ppv", 1, 10, wide=True)
    for channel in range(1, 4):
        address = 3 + (channel - 1) * 4
        add(f"vpv{channel}", address, 10)
        add(f"ipv{channel}", address + 1, 10)
        add(f"ppv{channel}", address + 2, 10, wide=True)
        energy_address = 59 + (channel - 1) * 4
        add(f"epv{channel}Today", energy_address, 10, wide=True)
        add(f"epv{channel}Total", energy_address + 2, 10, wide=True)
    add("pac", 35, 10, wide=True, signed=True)
    add("fac", 37, 100)
    for phase, address in zip("rst", (38, 42, 46), strict=True):
        add(f"vac{phase}", address, 10)
        add(f"iac{phase}", address + 1, 10)
        # These phase registers report apparent power (VA), not active power (W).
        add(f"sac{phase}", address + 2, 10, wide=True)
    for key, address in (("vacRs", 50), ("vacSt", 51), ("vacTr", 52)):
        add(key, address, 10)
    add("powerToday", 53, 10, wide=True)
    add("powerTotal", 55, 10, wide=True)
    add("temperature", 93, 10, signed=True)
    add("ipmTemperature", 94, 10, signed=True)
    add("temperature2", 95, 10, signed=True)
    add("faultValue", 105, 1)
    add("warnCode", 112, 1)
    return raw


class ModbusClient:
    """Poll one inverter at a time, using input register reads (FC04) only."""

    def __init__(self, host, port, unit, device_key, name, *, slow_bridge=True):
        self.host = host
        self.port = port
        self.unit = unit
        self.device_key = device_key
        self.name = name
        self.delay = 0.5 if slow_bridge else 0.25
        self._lock = asyncio.Lock()

    async def _read(self, reader, writer, transaction, address, count):
        writer.write(
            struct.pack(">HHHBBHH", transaction, 0, 6, self.unit, 4, address, count)
        )
        await writer.drain()
        header = await reader.readexactly(7)
        actual, protocol, length, unit = struct.unpack(">HHHB", header)
        if (
            actual != transaction
            or protocol != 0
            or unit != self.unit
            or not 3 <= length <= 254
        ):
            raise GrowattError("Invalid Modbus response header")
        payload = await reader.readexactly(length - 1)
        if len(payload) == 2 and payload[0] == 0x84:
            if payload[1] in (1, 2, 3):
                raise UnsupportedBlock(
                    "The inverter rejected this input register block"
                )
            raise GrowattError(f"Modbus exception {payload[1]}")
        if len(payload) != 2 + count * 2 or payload[:2] != bytes((4, count * 2)):
            raise GrowattError("Invalid Modbus input register response")
        return dict(
            zip(
                range(address, address + count),
                struct.unpack(f">{count}H", payload[2:]),
                strict=True,
            )
        )

    async def devices(self, plant_id):
        return [
            {
                "serial": self.device_key,
                "name": self.name,
                "model": "MOD TL3-X / X2(Pro)",
            }
        ]

    async def plant_data(self, plant_id):
        return {}

    async def realtime(self, device, plant_id):
        async with self._lock:
            return await self._poll()

    async def _poll(self):
        writer = None
        words = {}
        try:
            async with asyncio.timeout(15):
                reader, writer = await asyncio.open_connection(self.host, self.port)
                words.update(await self._read(reader, writer, 1, 0, 15))
                await asyncio.sleep(self.delay)
                words.update(await self._read(reader, writer, 2, 35, 22))
            for transaction, (address, count) in enumerate(
                ((59, 12), (93, 3), (105, 8)), start=3
            ):
                await asyncio.sleep(self.delay)
                try:
                    async with asyncio.timeout(3):
                        words.update(
                            await self._read(
                                reader, writer, transaction, address, count
                            )
                        )
                except UnsupportedBlock:
                    continue
                except (
                    TimeoutError,
                    OSError,
                    GrowattError,
                    asyncio.IncompleteReadError,
                ):
                    break
        except (TimeoutError, OSError, asyncio.IncompleteReadError) as err:
            raise GrowattError("Could not read the local Modbus device") from err
        finally:
            if writer:
                writer.close()
        raw = decode_registers(words)
        if not {"vpv1", "vpv2", "pac", "powerTotal"} <= raw.keys():
            raise GrowattError(
                "The selected MOD TL3-X profile did not return core telemetry"
            )
        return raw

    async def close(self):
        """Each poll owns and closes its socket."""
