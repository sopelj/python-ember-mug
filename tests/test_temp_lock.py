"""Tests for the temperature lock of the Travel Mug 2."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ember_mug.consts import DeviceModel, MugCharacteristic
from ember_mug.data import ModelInfo, MugData, MugFirmwareInfo

if TYPE_CHECKING:
    from ember_mug import EmberMug

ADDRESS = MugCharacteristic.CONTROL_REGISTER_ADDRESS.uuid
DATA = MugCharacteristic.CONTROL_REGISTER_DATA.uuid
TRAVEL_MUG_2_FIRMWARE = MugFirmwareInfo(version=396, hardware=6, bootloader=395)


class FakeRegisters:
    """Mug with registers behind the address and data characteristics."""

    def __init__(self, lock: bytes = b"\x00") -> None:
        """Start with the default register selected."""
        self.selected = 0
        self.values = {0x00: b"\x00", 0x1A: lock}
        self.applied = dict(self.values)
        self.writes: list[tuple[int, bytes]] = []
        self.ignore_data_writes = False
        self.is_connected = True

    async def write_gatt_char(self, uuid: object, data: bytearray, response: bool | None = None) -> None:
        """Select a register, or write to the selected one. Like a real mug, only apply that on the next select."""
        if uuid == ADDRESS:
            self.applied = dict(self.values)
            if data[0]:  # A real mug ignores selecting 0x00
                self.selected = data[0]
            return
        assert uuid == DATA
        self.writes.append((self.selected, bytes(data)))
        if not self.ignore_data_writes:
            self.values[self.selected] = bytes(data)

    async def read_gatt_char(self, uuid: object) -> bytearray:
        """Read the firmware or the selected register."""
        if uuid == MugCharacteristic.FIRMWARE.uuid:
            return bytearray(b"\x8c\x01\x06\x00\x8b\x01")
        assert uuid == DATA
        return bytearray(self.values[self.selected])


@pytest.fixture
def registers() -> FakeRegisters:
    return FakeRegisters()


@pytest.fixture
def travel_mug(ember_mug: EmberMug, registers: FakeRegisters) -> EmberMug:
    ember_mug.data.model_info = ModelInfo(DeviceModel.TRAVEL_MUG_12_OZ)
    ember_mug.data.firmware = TRAVEL_MUG_2_FIRMWARE
    ember_mug._client = registers  # type: ignore[assignment]
    return ember_mug


@pytest.mark.parametrize(
    ("model", "hardware", "version", "expected"),
    [
        (DeviceModel.TRAVEL_MUG_12_OZ, 6, 396, True),
        (DeviceModel.TRAVEL_MUG_12_OZ, 6, 369, True),
        (DeviceModel.TRAVEL_MUG_12_OZ, 6, 368, False),
        (DeviceModel.TRAVEL_MUG_12_OZ, 7, 1, True),
        (DeviceModel.TRAVEL_MUG_12_OZ, 5, 400, False),
        (DeviceModel.MUG_2_10_OZ, 6, 396, False),
        (DeviceModel.MUG_3_10_OZ, 7, 396, False),
    ],
)
def test_supports_temp_lock(model: DeviceModel, hardware: int, version: int, expected: bool) -> None:
    data = MugData(ModelInfo(model))
    assert data.supports_temp_lock is False  # Firmware not known yet
    data.firmware = MugFirmwareInfo(version=version, hardware=hardware, bootloader=1)
    assert data.supports_temp_lock is expected


@pytest.mark.parametrize(("value", "expected"), [(b"\x00", False), (b"\x01", True), (b"\x01\x00", True)])
async def test_get_temp_lock(travel_mug: EmberMug, registers: FakeRegisters, value: bytes, expected: bool) -> None:
    registers.values[0x1A] = value
    assert await travel_mug.get_temp_lock() is expected
    assert registers.writes == []


async def test_get_temp_lock_fetches_firmware(travel_mug: EmberMug) -> None:
    travel_mug.data.firmware = None
    assert await travel_mug.get_temp_lock() is False
    assert travel_mug.data.firmware == TRAVEL_MUG_2_FIRMWARE


@pytest.mark.parametrize("locked", [True, False])
async def test_set_temp_lock(travel_mug: EmberMug, registers: FakeRegisters, locked: bool) -> None:
    registers.values[0x1A] = bytes([not locked])
    assert await travel_mug.set_temp_lock(locked) is locked
    assert travel_mug.data.temp_lock is locked
    assert registers.applied[0x1A] == bytes([locked])
    assert registers.writes == [(0x1A, bytes([locked]))]


async def test_set_temp_lock_reports_actual_state(travel_mug: EmberMug, registers: FakeRegisters) -> None:
    registers.ignore_data_writes = True
    assert await travel_mug.set_temp_lock(True) is False
    assert travel_mug.data.temp_lock is False


@pytest.mark.parametrize("value", [b"", b"\x02", b"\x01\x01"])
async def test_unexpected_value_is_never_overwritten(
    travel_mug: EmberMug,
    registers: FakeRegisters,
    value: bytes,
) -> None:
    registers.values[0x1A] = value
    with pytest.raises(ValueError, match="Unexpected temperature lock value"):
        await travel_mug.get_temp_lock()
    with pytest.raises(ValueError, match="Unexpected temperature lock value"):
        await travel_mug.set_temp_lock(True)
    assert registers.writes == []


@pytest.mark.parametrize(("firmware", "expected"), [(TRAVEL_MUG_2_FIRMWARE, None), (None, 1)])
async def test_battery_voltage_is_not_the_lock(
    travel_mug: EmberMug,
    registers: FakeRegisters,
    firmware: MugFirmwareInfo | None,
    expected: int | None,
) -> None:
    """They share a characteristic, so do not update battery_voltage on mugs with the lock."""
    travel_mug.data.firmware = firmware
    registers.selected = 0x1A
    registers.values[0x1A] = b"\x01"
    travel_mug._queued_updates = {"battery_voltage"}
    await travel_mug.update_queued_attributes()
    assert travel_mug.data.battery_voltage == expected


async def test_temp_lock_not_supported(ember_mug: EmberMug, registers: FakeRegisters) -> None:
    ember_mug._client = registers  # type: ignore[assignment]
    with pytest.raises(NotImplementedError, match="does not have a temperature lock"):
        await ember_mug.get_temp_lock()
    with pytest.raises(NotImplementedError, match="does not have a temperature lock"):
        await ember_mug.set_temp_lock(True)
    assert registers.writes == []
    assert registers.selected == 0
