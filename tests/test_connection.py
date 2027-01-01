"""Tests for `ember_mug.mug connections`."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, call, patch
from zoneinfo import ZoneInfo

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from ember_mug.consts import (
    INITIAL_ATTRS,
    UPDATE_ATTRS,
    DeviceModel,
    MugCharacteristic,
    TemperatureUnit,
    VolumeLevel,
)
from ember_mug.data import Colour, ModelInfo
from ember_mug.mug import EmberMug
from tests.conftest import TEST_MUG_ADVERTISEMENT

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    class MockMug(EmberMug):
        """For type checking."""

        _client: AsyncMock


@patch("ember_mug.mug.IS_LINUX", True)
async def test_adapter_with_bluez(ble_device: BLEDevice):
    mug = EmberMug(ble_device, ModelInfo(), adapter="hci0")
    assert mug._client_kwargs["adapter"] == "hci0"


@patch("ember_mug.mug.IS_LINUX", False)
async def test_adapter_without_bluez(ble_device: BLEDevice):
    expected_message = "The adapter option is only valid for the Linux BlueZ Backend."
    with pytest.raises(ValueError, match=expected_message):
        EmberMug(ble_device, ModelInfo(), adapter="hci0")


EXPECTED_TEST_UDSK = bytes.fromhex("61a973d8efb8d0e569a59923793204931b3643cb")


@patch("ember_mug.mug.EmberMug.subscribe")
@patch("ember_mug.mug.EmberMug._prepare_session")
@patch("ember_mug.mug.establish_connection")
async def test_connect(
    mock_establish_connection: Mock,
    mug_prepare_session: Mock,
    mug_subscribe: Mock,
    ember_mug: MockMug,
) -> None:
    # Already connected
    ember_mug._client = AsyncMock()
    ember_mug._client.is_connected = True
    async with ember_mug.connection():
        pass
    mug_subscribe.assert_not_called()
    mug_prepare_session.assert_not_called()
    mock_establish_connection.assert_not_called()

    # Not connected
    mock_disconnect = AsyncMock()
    with patch.multiple(ember_mug, _client=None, disconnect=mock_disconnect):
        async with ember_mug.connection():
            pass

        mock_establish_connection.assert_called()
        mug_prepare_session.assert_called()
        mug_subscribe.assert_called()
        assert ember_mug._client is not None
        mock_disconnect.assert_called()


@patch("ember_mug.mug.logger")
@patch("ember_mug.mug.establish_connection")
async def test_connect_error(
    mock_establish_connection: Mock,
    mock_logger: Mock,
    ember_mug: MockMug,
) -> None:
    ember_mug._client = None  # type: ignore[assignment]
    mock_establish_connection.side_effect = BleakError("bleak-error")
    with pytest.raises(BleakError, match="bleak-error"):
        await ember_mug._ensure_connection()
    device, exception = mock_logger.debug.mock_calls[1].args[1:]
    assert device == ember_mug.device
    assert isinstance(exception, BleakError)


@patch("ember_mug.mug.logger")
@patch("ember_mug.mug.establish_connection")
async def test_prepare_session_pairing_exceptions_esphome(
    mock_establish_connection: Mock,
    mock_logger: Mock,
    ember_mug: MockMug,
) -> None:
    ember_mug._client.is_connected = False
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = BleakError
    mock_client.pair.side_effect = NotImplementedError
    mock_establish_connection.return_value = mock_client
    with patch.object(ember_mug, "subscribe", AsyncMock()):
        await ember_mug._ensure_connection()

    mock_establish_connection.assert_called_once()
    mock_logger.warning.assert_called_with(
        "Pairing not implemented. "
        "If your mug is still in pairing mode (blinking blue) tap the button on the bottom to exit.",
    )


@patch("ember_mug.mug.establish_connection")
async def test_prepare_session_pairing_exceptions(
    mock_establish_connection: Mock,
    ember_mug: MockMug,
) -> None:
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = BleakError
    mock_client.pair.side_effect = BleakError
    mock_establish_connection.return_value = mock_client
    with patch.object(ember_mug, "subscribe", AsyncMock()):
        await ember_mug._ensure_connection()


@patch("ember_mug.mug.establish_connection")
async def test_connect_udsk_set(mock_establish_connection: Mock, ember_mug: MockMug) -> None:
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = [b"dsk", EXPECTED_TEST_UDSK]
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    await ember_mug._ensure_connection()
    assert ember_mug.can_write is True
    # Nothing else to read
    assert mock_client.read_gatt_char.call_count == 2
    mock_client.start_notify.assert_called_once()


@pytest.mark.parametrize(
    ("known_udsk", "mug_udsk", "can_write"),
    [
        ("", b"\x00udsk", True),
        ("udsk", bytes(20), False),
        ("udsk", BleakError, True),
        ("udsk", TimeoutError, True),
        ("udsk", EOFError, True),
    ],
    ids=["has-udsk", "lost-udsk", "read-error", "read-timeout", "read-eof"],
)
@patch("ember_mug.mug.establish_connection")
async def test_connect_udsk_not_set(
    mock_establish_connection: Mock,
    known_udsk: str,
    mug_udsk: bytes | type[Exception],
    can_write: bool,
    ember_mug: MockMug,
) -> None:
    # Depends on the UDSK the mug has now, or on the last known one if it can't be read
    ember_mug.data.udsk = known_udsk
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = [b"dsk", mug_udsk]
    mock_client.write_gatt_char.side_effect = BleakError
    mock_client.pair.side_effect = BleakError
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    await ember_mug._ensure_connection()
    assert ember_mug.can_write is can_write
    mock_client.start_notify.assert_called_once()
    # Checked after subscribing
    assert mock_client.mock_calls[-1] == call.read_gatt_char(MugCharacteristic.UDSK.uuid)


@pytest.mark.parametrize(
    ("read", "write", "pair"),
    [
        ([TimeoutError, b"udsk"], None, None),
        ([b"dsk", b"udsk"], TimeoutError, None),
        ([BleakError, b"udsk"], None, TimeoutError),
    ],
    ids=["read-dsk", "write-udsk", "pair"],
)
@patch("ember_mug.mug.establish_connection")
async def test_connect_timeout(
    mock_establish_connection: Mock,
    read: list[bytes | type[Exception]],
    write: type[Exception] | None,
    pair: type[Exception] | None,
    ember_mug: MockMug,
) -> None:
    # A timeout is a TimeoutError and not a BleakError, e.g. with ESPHome proxies
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = read
    mock_client.write_gatt_char.side_effect = write
    mock_client.pair.side_effect = pair
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    await ember_mug._ensure_connection()
    # Not raised: subscribe and check the UDSK the mug has
    assert mock_client.read_gatt_char.call_count == 2
    mock_client.read_gatt_char.assert_called_with(MugCharacteristic.UDSK.uuid)
    mock_client.start_notify.assert_called_once()
    assert ember_mug.can_write is True


@pytest.mark.parametrize(
    ("read", "write", "can_write"),
    [
        ([TimeoutError, bytes(20), b"dsk", EXPECTED_TEST_UDSK], None, True),
        ([b"dsk", bytes(20), b"dsk", EXPECTED_TEST_UDSK], [TimeoutError, None], True),
        ([TimeoutError, bytes(20), TimeoutError], None, False),
        ([TimeoutError, bytes(20), EOFError], None, False),
        ([TimeoutError, TimeoutError], None, False),
        ([TimeoutError, BleakError], None, False),
    ],
    ids=["read-dsk", "write-udsk", "times-out-again", "eof-again", "no-answer", "read-error"],
)
@patch("ember_mug.mug.establish_connection")
async def test_connect_timeout_without_udsk(
    mock_establish_connection: Mock,
    read: list[bytes | type[Exception]],
    write: list[type[Exception] | None] | None,
    can_write: bool,
    ember_mug: MockMug,
) -> None:
    # Only tried again, once, if the mug answers in the meantime
    ember_mug.data.udsk = None
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = read
    mock_client.write_gatt_char.side_effect = write
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    await ember_mug._ensure_connection()
    assert mock_client.read_gatt_char.call_count == len(read)
    assert ember_mug.can_write is can_write
    mock_client.start_notify.assert_called_once()


@pytest.mark.parametrize("method", ["start_notify", "read_gatt_char"], ids=["subscribing", "checking-udsk"])
@patch("ember_mug.mug.establish_connection")
async def test_connect_disconnect_called(mock_establish_connection: Mock, method: str, ember_mug: MockMug) -> None:
    async def disconnect(uuid: object, *_: object) -> bytes:
        if uuid != MugCharacteristic.DSK.uuid:
            # It doesn't wait for the connection to be set up when the link is down
            mock_client.is_connected = False
            await ember_mug.disconnect()
        return b"dsk"

    mock_client = AsyncMock()
    mock_client.read_gatt_char.return_value = b"dsk"
    mock_client.write_gatt_char.side_effect = BleakError
    getattr(mock_client, method).side_effect = disconnect
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    with pytest.raises(BleakError, match="Disconnected while connecting"):
        await ember_mug._ensure_connection()


@pytest.mark.parametrize(
    ("fails", "disconnects"),
    [("read_gatt_char", "pair"), ("write_gatt_char", "pair"), (None, "write_gatt_char")],
    ids=["pairing-for-dsk", "pairing-for-udsk", "writing-udsk"],
)
@patch("ember_mug.mug.establish_connection")
async def test_connect_disconnect_called_while_preparing(
    mock_establish_connection: Mock,
    fails: str | None,
    disconnects: str,
    ember_mug: MockMug,
) -> None:
    def operation(name: str) -> Callable[..., Awaitable[bytes]]:
        async def run(*_: object, **__: object) -> bytes:
            if name == fails or not mock_client.is_connected:
                raise BleakError
            if name == disconnects:
                mock_client.is_connected = False
                await ember_mug.disconnect()
            return b"dsk"

        return run

    mock_client = AsyncMock(is_connected=True)
    for name in ("read_gatt_char", "write_gatt_char", "pair"):
        getattr(mock_client, name).side_effect = operation(name)
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    with pytest.raises(BleakError, match="Disconnected while connecting"):
        await ember_mug._ensure_connection()


@pytest.mark.parametrize("disconnect_at", [1, 2, 3], ids=["read-dsk", "checking-udsk", "trying-again"])
@patch("ember_mug.mug.establish_connection")
async def test_connect_disconnect_called_without_udsk(
    mock_establish_connection: Mock,
    disconnect_at: int,
    ember_mug: MockMug,
) -> None:
    async def read(uuid: object) -> bytes:
        read_count = mock_client.read_gatt_char.call_count
        if read_count == disconnect_at:
            mock_client.is_connected = False
            await ember_mug.disconnect()
        if read_count == 1:
            raise TimeoutError
        if not mock_client.is_connected and read_count > disconnect_at:
            raise BleakError
        return bytes(20) if uuid == MugCharacteristic.UDSK.uuid else b"dsk"

    ember_mug.data.udsk = None
    mock_client = AsyncMock()
    mock_client.read_gatt_char.side_effect = read
    mock_client.write_gatt_char.side_effect = BleakError
    mock_client.pair.side_effect = BleakError
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    with pytest.raises(BleakError, match="Disconnected while connecting"):
        await ember_mug._ensure_connection()
    assert ember_mug.can_write is False


@pytest.mark.parametrize("disconnect", ["works", "fails", "hangs"])
@pytest.mark.parametrize("step", ["read-dsk", "pair", "write-udsk", "subscribe", "check-udsk"])
@patch("ember_mug.mug.CLEANUP_TIMEOUT", 0.01)
@patch("ember_mug.mug.establish_connection")
async def test_connect_cancelled(
    mock_establish_connection: Mock,
    step: str,
    disconnect: str,
    ember_mug: MockMug,
) -> None:
    waiting = asyncio.Event()

    async def hang(*_: object, **__: object) -> None:
        waiting.set()
        await asyncio.Event().wait()

    async def read(uuid: object) -> bytes:
        if step == "read-dsk" or (step == "check-udsk" and uuid == MugCharacteristic.UDSK.uuid):
            await hang()
        if step == "pair":
            raise BleakError
        return b"dsk"

    async def mock_disconnect() -> None:
        if disconnect == "fails":
            raise BleakError
        if disconnect == "hangs":
            await asyncio.Event().wait()
        mock_client.is_connected = False

    mock_client = AsyncMock(is_connected=True)
    mock_client.read_gatt_char.side_effect = read
    mock_client.pair.side_effect = hang if step == "pair" else BleakError
    mock_client.write_gatt_char.side_effect = hang if step == "write-udsk" else BleakError
    mock_client.start_notify.side_effect = hang if step == "subscribe" else None
    mock_client.disconnect.side_effect = mock_disconnect
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    task = asyncio.create_task(ember_mug._ensure_connection())
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    mock_client.disconnect.assert_called_once()
    assert ember_mug._session_prepared is False
    # Kept even if it couldn't be closed, so disconnect() can try again
    assert ember_mug._client is mock_client

    # The next use makes a new connection once it's closed
    mock_client.is_connected = False
    new_client = AsyncMock(is_connected=True)
    new_client.read_gatt_char.side_effect = [b"dsk", EXPECTED_TEST_UDSK]
    mock_establish_connection.return_value = new_client
    await ember_mug._ensure_connection()
    assert ember_mug._client is new_client
    assert ember_mug.can_write is True
    new_client.start_notify.assert_called_once()


@patch("ember_mug.mug.establish_connection")
async def test_connect_cancelled_after_udsk_set(mock_establish_connection: Mock, ember_mug: MockMug) -> None:
    mock_client = AsyncMock(is_connected=True)
    mock_client.read_gatt_char.side_effect = [b"dsk", EXPECTED_TEST_UDSK]
    mock_client.start_notify.side_effect = asyncio.CancelledError
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    with pytest.raises(asyncio.CancelledError):
        await ember_mug._ensure_connection()
    mock_client.disconnect.assert_called_once()
    assert ember_mug._session_prepared is False


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "not-closed"])
async def test_connection_dropped_while_waiting(closed: bool, ember_mug: MockMug) -> None:
    mock_client = AsyncMock(is_connected=True)
    mock_client.read_gatt_char.side_effect = BleakError("Not connected")
    ember_mug._client = mock_client
    async with ember_mug._connect_lock, ember_mug._operation_lock:
        disconnect = asyncio.create_task(ember_mug.disconnect())
        read = asyncio.create_task(ember_mug.get_liquid_level())
        await asyncio.sleep(0)
        if closed:
            mock_client.is_connected = False
        else:
            ember_mug._client = None  # type: ignore[assignment]
    await disconnect
    with pytest.raises(BleakError, match="Not connected"):
        await read
    mock_client.stop_notify.assert_not_called()
    mock_client.disconnect.assert_not_called()


@pytest.mark.parametrize("error", [asyncio.CancelledError, EOFError], ids=["cancelled", "failed"])
@patch("ember_mug.mug.establish_connection")
async def test_connect_cancelled_while_disconnecting(
    mock_establish_connection: Mock,
    error: type[BaseException],
    ember_mug: MockMug,
) -> None:
    disconnecting = asyncio.Event()

    async def hang() -> None:
        disconnecting.set()
        await asyncio.Event().wait()

    mock_client = AsyncMock(is_connected=True)
    mock_client.read_gatt_char.side_effect = error
    mock_client.disconnect.side_effect = hang
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    task = asyncio.create_task(ember_mug._ensure_connection())
    await disconnecting.wait()
    task.cancel()
    # Doesn't wait for the disconnect
    done, _ = await asyncio.wait([task], timeout=1)
    assert task in done
    assert task.cancelled()
    assert ember_mug._client is mock_client
    assert ember_mug._connect_lock.locked() is False


@patch("ember_mug.mug.establish_connection")
async def test_connect_unexpected_error(mock_establish_connection: Mock, ember_mug: MockMug) -> None:
    mock_client = AsyncMock(is_connected=True)
    mock_client.read_gatt_char.side_effect = EOFError
    mock_establish_connection.return_value = mock_client
    ember_mug._client = None  # type: ignore[assignment]

    with pytest.raises(EOFError):
        await ember_mug._ensure_connection()
    mock_client.disconnect.assert_called_once()


@pytest.mark.parametrize("error", [BleakError, TimeoutError, KeyError])
async def test_disconnect_unsubscribe_fails(error: type[Exception], ember_mug: MockMug) -> None:
    mock_client = AsyncMock(is_connected=True)
    mock_client.stop_notify.side_effect = error
    ember_mug._client = mock_client

    await ember_mug.disconnect()
    mock_client.disconnect.assert_called_once()
    assert ember_mug._client is None


async def test_disconnect_called_while_disconnecting(ember_mug: MockMug) -> None:
    async def stop_notify(*_: object) -> None:
        # It doesn't wait for the other one when the link is down
        mock_client.is_connected = False
        await ember_mug.disconnect()

    mock_client = AsyncMock(is_connected=True)
    mock_client.stop_notify.side_effect = stop_notify
    ember_mug._client = mock_client

    await ember_mug.disconnect()
    mock_client.disconnect.assert_called_once()
    assert ember_mug._client is None


async def test_prepare_session_success(ember_mug: MockMug) -> None:
    ember_mug._client.read_gatt_char = AsyncMock(side_effect=[b"dsk", EXPECTED_TEST_UDSK])
    ember_mug._client.write_gatt_char = AsyncMock()

    assert await ember_mug._prepare_session() is True
    assert ember_mug.can_write is True
    assert ember_mug.data.dsk == "ZHNr"
    assert ember_mug.data.udsk == "Yalz2O+40OVppZkjeTIEkxs2Q8s="
    ember_mug._client.pair.assert_not_called()
    ember_mug._client.write_gatt_char.assert_called_once_with(
        MugCharacteristic.UDSK.uuid,
        bytearray(EXPECTED_TEST_UDSK),
        response=True,
    )


async def test_prepare_session_pairs_after_dsk_failure(ember_mug: MockMug) -> None:
    ember_mug._client.read_gatt_char = AsyncMock(side_effect=[BleakError("auth"), b"dsk", EXPECTED_TEST_UDSK])
    ember_mug._client.pair = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()

    assert await ember_mug._prepare_session() is True
    ember_mug._client.pair.assert_called_once()
    assert ember_mug.can_write is True


async def test_prepare_session_pairs_after_udsk_write_failure(ember_mug: MockMug) -> None:
    ember_mug._client.read_gatt_char = AsyncMock(side_effect=[b"dsk", EXPECTED_TEST_UDSK])
    ember_mug._client.pair = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock(side_effect=[BleakError("auth"), None])

    assert await ember_mug._prepare_session() is True
    ember_mug._client.pair.assert_called_once()
    assert ember_mug._client.write_gatt_char.call_count == 2
    assert ember_mug.can_write is True


async def test_prepare_session_invalid_address(ember_mug: MockMug) -> None:
    ember_mug.device = BLEDevice(address="00000000-0000-0000-0000-000000000000", name="Ember Ceramic Mug", details={})
    ember_mug._client.read_gatt_char = AsyncMock(return_value=b"dsk")
    ember_mug._client.write_gatt_char = AsyncMock()

    assert await ember_mug._prepare_session() is False
    assert ember_mug.can_write is False
    ember_mug._client.write_gatt_char.assert_not_called()


async def test_prepare_session_udsk_mismatch(ember_mug: MockMug) -> None:
    ember_mug._client.read_gatt_char = AsyncMock(side_effect=[b"dsk", b"wrong"])
    ember_mug._client.write_gatt_char = AsyncMock()

    assert await ember_mug._prepare_session() is False
    assert ember_mug.can_write is False


async def test_disconnect(ember_mug: MockMug) -> None:
    mock_client = AsyncMock()
    ember_mug._client = mock_client

    mock_client.is_connected = False
    await ember_mug.disconnect()
    assert ember_mug._client is None
    mock_client.disconnect.assert_not_called()

    mock_client.is_connected = True
    ember_mug._client = mock_client
    await ember_mug.disconnect()
    assert ember_mug._client is None
    mock_client.disconnect.assert_called()


@patch("ember_mug.mug.logger")
def test_disconnect_callback(mock_logger: Mock, ember_mug: MockMug) -> None:
    ember_mug._expected_disconnect = True
    ember_mug._disconnect_callback(AsyncMock())
    mock_logger.debug.assert_called_with("Disconnect callback called")
    mock_logger.reset_mock()

    ember_mug._expected_disconnect = False
    ember_mug._disconnect_callback(AsyncMock())
    mock_logger.debug.assert_called_with("Unexpectedly disconnected")


@patch("ember_mug.mug.logger")
async def test_read(
    mock_logger: Mock,
    ember_mug: MockMug,
) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"TEST")
        await ember_mug._read(MugCharacteristic.MUG_NAME)
        ember_mug._client.read_gatt_char.assert_called_with(
            MugCharacteristic.MUG_NAME.uuid,
        )
        mock_logger.debug.assert_called_with(
            "Read attribute '%s' with value '%s'",
            MugCharacteristic.MUG_NAME,
            b"TEST",
        )


@patch("ember_mug.mug.logger")
async def test_write(mock_logger: Mock, ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        test_name = bytearray(b"TEST")
        ember_mug._client.write_gatt_char = AsyncMock()
        await ember_mug._write(
            MugCharacteristic.MUG_NAME,
            test_name,
        )
        ember_mug._client.write_gatt_char.assert_called_with(
            MugCharacteristic.MUG_NAME.uuid,
            test_name,
        )
        mock_logger.debug.assert_called_with(
            "Wrote '%s' to attribute '%s'",
            test_name,
            MugCharacteristic.MUG_NAME,
        )

        ember_mug._client = AsyncMock()
        ember_mug._client.write_gatt_char = AsyncMock(side_effect=BleakError("bleak-error"))
        with pytest.raises(BleakError, match="bleak-error"):
            await ember_mug._write(
                MugCharacteristic.MUG_NAME,
                test_name,
            )
        ember_mug._client.write_gatt_char.assert_called_with(
            MugCharacteristic.MUG_NAME.uuid,
            test_name,
        )
        msg, data, char, exception = mock_logger.error.mock_calls[0].args
        assert msg == "Failed to write '%s' to attribute '%s': %s"
        assert data == test_name
        assert char == MugCharacteristic.MUG_NAME
        assert isinstance(exception, BleakError)


def test_ble_event_callback(ember_mug: MockMug) -> None:
    new_device = BLEDevice(address="BA:36:a5:be:88:cb", name="Ember Ceramic Mug", details={})
    ember_mug.data.model_info.model = None
    assert ember_mug.device.address != new_device.address
    ember_mug.ble_event_callback(new_device, TEST_MUG_ADVERTISEMENT)
    assert ember_mug.model_name == DeviceModel.MUG_2_10_OZ
    assert ember_mug.device.address == new_device.address


def test_can_write(ember_mug: MockMug) -> None:
    ember_mug._session_prepared = True
    assert ember_mug.can_write is True

    ember_mug._session_prepared = False
    assert ember_mug.can_write is False

    # The mug already has a UDSK
    ember_mug.data.udsk = "udsk"
    assert ember_mug.can_write is True

    ember_mug.data.udsk = None
    assert ember_mug.can_write is False


def test_has_attribute(ember_mug: MockMug) -> None:
    ember_mug.data.model_info.model = DeviceModel.CUP_6_OZ
    assert ember_mug.has_attribute("name") is False
    ember_mug.data.model_info = ModelInfo(DeviceModel.MUG_2_10_OZ)
    assert ember_mug.has_attribute("name") is True


async def test_get_mug_meta(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"Yw====-ABCDEFGHIJ")
        meta = await ember_mug.get_meta()
        assert meta.mug_id == "WXc9PT09"
        assert meta.serial_number == "ABCDEFGHIJ"
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.MUG_ID.uuid)


async def test_get_mug_battery(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"5\x01")
        battery = await ember_mug.get_battery()
        assert battery.percent == 53.00
        assert battery.on_charging_base is True
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.BATTERY.uuid)


async def test_get_mug_led_colour(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\xf4\x00\xa1\xff")
        colour = await ember_mug.get_led_colour()
        assert colour.as_hex() == "#f400a1"
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.LED.uuid)


async def test_make_writable(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        ember_mug._session_prepared = True
        await ember_mug.make_writable()
        mock_ensure_connection.assert_not_called()

        ember_mug._session_prepared = False
        await ember_mug.make_writable()
        mock_ensure_connection.assert_called_once()

        # A known UDSK doesn't skip connecting
        ember_mug.data.udsk = "udsk"
        assert await ember_mug.make_writable() is True
        assert mock_ensure_connection.call_count == 2


async def test_make_writable_returns_false_without_prepared_session(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._session_prepared = False
        assert await ember_mug.make_writable() is False


async def test_pair(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.pair = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.pair()
        mock_ensure_connection.assert_called_once()
        ember_mug._client.pair.assert_called_once()


async def test_set_mug_led_colour(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_led_colour(Colour(244, 0, 161))
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.LED.uuid,
            bytearray(b"\xf4\x00\xa1\xff"),
        )


async def test_set_volume_level_travel_mug(ember_mug: MockMug) -> None:
    ember_mug.data.model_info.model = DeviceModel.TRAVEL_MUG_12_OZ
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_volume_level(VolumeLevel.HIGH)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.VOLUME.uuid,
            bytearray(b"\02"),
        )
        mock_ensure_connection.reset_mock()
        ember_mug._client.write_gatt_char.reset_mock()

        await ember_mug.set_volume_level(0)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.VOLUME.uuid,
            bytearray(b"\00"),
        )


async def test_set_volume_level_mug(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        error = "The mug does not have the volume_level attribute"
        with pytest.raises(NotImplementedError, match=error):
            await ember_mug.set_volume_level(VolumeLevel.HIGH)
        mock_ensure_connection.assert_not_called()
        ember_mug._client.write_gatt_char.assert_not_called()


async def test_get_mug_target_temp(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\xcd\x15")
        assert (await ember_mug.get_target_temp()) == 55.81
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.TARGET_TEMPERATURE.uuid)


@pytest.mark.parametrize(
    ("value", "expected", "use_metric"),
    [
        (54, b"\x18\x15", True),
        (55.81, b"\xcd\x15", True),
        (132.45, b"\xcd\x15", False),
        (120, b"\x19\x13", False),
    ],
)
async def test_set_mug_target_temp(
    ember_mug: MockMug,
    value: float,
    expected: bytes,
    use_metric: bool,
) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    ember_mug.data.use_metric = use_metric

    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_target_temp(value)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.TARGET_TEMPERATURE.uuid,
            bytearray(expected),
        )


@pytest.mark.parametrize(
    ("value", "error", "use_metric", "unit"),
    [
        (30, "Temperature '200' is not between 49 and 63 or 0.", True, TemperatureUnit.CELSIUS),
        (65, "Temperature '200' is not between 49 and 63 or 0.", True, TemperatureUnit.CELSIUS),
        (30, "Temperature '200' is not between 49 and 63 or 0.", True, TemperatureUnit.FAHRENHEIT),
        (65, "Temperature '200' is not between 49 and 63 or 0.", True, TemperatureUnit.FAHRENHEIT),
        (30, "Temperature '200' is not between 120 and 145 or 0.", False, TemperatureUnit.CELSIUS),
        (150, "Temperature '200' is not between 120 and 145 or 0.", False, TemperatureUnit.CELSIUS),
        (30, "Temperature '200' is not between 120 and 145 or 0.", False, TemperatureUnit.FAHRENHEIT),
        (150, "Temperature '200' is not between 120 and 145 or 0.", False, TemperatureUnit.FAHRENHEIT),
    ],
)
async def test_set_mug_target_temp_errors(
    ember_mug: MockMug,
    value: float,
    error: str,
    use_metric: bool,
    unit: TemperatureUnit,
) -> None:
    ember_mug._client.write_gatt_char = AsyncMock()
    ember_mug.data.use_metric = use_metric
    ember_mug.data.temperature_unit = unit

    with pytest.raises(ValueError, match=error):
        await ember_mug.set_target_temp(200)


async def test_get_mug_current_temp(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\xcd\x15")
        assert (await ember_mug.get_current_temp()) == 55.81
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.CURRENT_TEMPERATURE.uuid)


async def test_get_mug_liquid_level(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\n")
        assert (await ember_mug.get_liquid_level()) == 10
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.LIQUID_LEVEL.uuid)


async def test_get_mug_liquid_state(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\x06")
        assert (await ember_mug.get_liquid_state()) == 6
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.LIQUID_STATE.uuid)


async def test_get_mug_name(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"Mug Name")
        assert (await ember_mug.get_name()) == "Mug Name"
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.MUG_NAME.uuid)

        ember_mug.data.model_info = ModelInfo(DeviceModel.CUP_6_OZ)
        with pytest.raises(NotImplementedError):
            await ember_mug.get_name()


async def test_set_mug_name(ember_mug: MockMug) -> None:
    invalid_name = "Name cannot contain any special characters and must be 16 characters or less"
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()), pytest.raises(ValueError, match=invalid_name):
        await ember_mug.set_name("Hé!")

    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_name("Mug name")
        mock_ensure_connection.assert_called()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.MUG_NAME.uuid,
            bytearray(b"Mug name"),
        )

        ember_mug.data.model_info = ModelInfo(DeviceModel.CUP_6_OZ)
        error = "The cup does not have the name attribute"
        with pytest.raises(NotImplementedError, match=error):
            await ember_mug.set_name("Test")


async def test_get_mug_udsk(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"abcd12345")
        assert (await ember_mug.get_udsk()) == "YWJjZDEyMzQ1"
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.UDSK.uuid)

        # The mug doesn't have one
        ember_mug.data.udsk = "udsk"
        ember_mug._client.read_gatt_char = AsyncMock(return_value=bytearray(20))
        assert (await ember_mug.get_udsk()) is None

        # Unknown, so keep the last known one
        ember_mug._client.read_gatt_char = AsyncMock(side_effect=BleakError)
        assert (await ember_mug.get_udsk()) == "udsk"


async def test_set_mug_udsk(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_udsk(EXPECTED_TEST_UDSK)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.UDSK.uuid,
            bytearray(EXPECTED_TEST_UDSK),
        )
        assert ember_mug.data.udsk is not None
        await ember_mug.set_udsk(bytes(20))
        assert ember_mug.data.udsk is None


async def test_get_mug_dsk(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"abcd12345")
        assert (await ember_mug.get_dsk()) == "YWJjZDEyMzQ1"
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"something else")
        assert (await ember_mug.get_dsk()) == "c29tZXRoaW5nIGVsc2U="
        ember_mug._client.read_gatt_char.assert_called_with(MugCharacteristic.DSK.uuid)


async def test_get_mug_temperature_unit(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\x01")
        assert (await ember_mug.get_temperature_unit()) == TemperatureUnit.FAHRENHEIT
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.TEMPERATURE_UNIT.uuid)
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\x00")
        assert (await ember_mug.get_temperature_unit()) == TemperatureUnit.CELSIUS
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.TEMPERATURE_UNIT.uuid)


async def test_set_mug_temperature_unit(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_temperature_unit(TemperatureUnit.CELSIUS)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.TEMPERATURE_UNIT.uuid,
            bytearray(b"\x00"),
        )


async def test_get_mug_battery_voltage(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\x01")
        assert (await ember_mug.get_battery_voltage()) == 1
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.CONTROL_REGISTER_DATA.uuid)


async def test_get_mug_date_time_zone(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"\xfaC\xadj\xfc")
        date_time = await ember_mug.get_date_time_zone()
        assert isinstance(date_time, datetime)
        assert date_time.timestamp() == 1789740026.0
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.DATE_TIME_AND_ZONE.uuid)


async def test_set_mug_date_time_zone(ember_mug: MockMug) -> None:
    mock_ensure_connection = AsyncMock()
    ember_mug._client.write_gatt_char = AsyncMock()
    date_time = datetime(2026, 9, 18, 10, 0, 26, 889633, tzinfo=ZoneInfo(key="America/Montreal"))
    with patch.object(ember_mug, "_ensure_connection", mock_ensure_connection):
        await ember_mug.set_date_time_zone(date_time)
        mock_ensure_connection.assert_called_once()
        ember_mug._client.write_gatt_char.assert_called_once_with(
            MugCharacteristic.DATE_TIME_AND_ZONE.uuid,
            bytearray(b"\xfaC\xadj\xfc"),
        )


async def test_read_firmware(ember_mug: MockMug) -> None:
    with patch.object(ember_mug, "_ensure_connection", AsyncMock()):
        ember_mug._client.read_gatt_char = AsyncMock(return_value=b"c\x01\x80\x00\x12\x00")
        firmware = await ember_mug.get_firmware()
        assert firmware.version == 355
        assert firmware.hardware == 128
        assert firmware.bootloader == 18
        ember_mug._client.read_gatt_char.assert_called_once_with(MugCharacteristic.FIRMWARE.uuid)


async def test_mug_update_initial(ember_mug: MockMug) -> None:
    mock_update = AsyncMock(return_value={})
    with patch.multiple(ember_mug, _ensure_connection=AsyncMock(), _update_multiple=mock_update):
        ember_mug.data.model_info = ModelInfo()
        assert (await ember_mug.update_initial()) == {}
        mock_update.assert_called_once_with(INITIAL_ATTRS)


async def test_mug_update_all(ember_mug: MockMug) -> None:
    mock_update = AsyncMock(return_value={})
    with patch.multiple(ember_mug, _ensure_connection=AsyncMock(), _update_multiple=mock_update):
        assert (await ember_mug.update_all()) == {}
        mock_update.assert_called_once_with(UPDATE_ATTRS)


async def test_mug_update_multiple(ember_mug: MockMug) -> None:
    mock_get_name = AsyncMock(return_value="name")

    with (
        patch.multiple(ember_mug, get_name=mock_get_name),
        patch.object(ember_mug.data, "update_info") as mock_update_info,
    ):
        await ember_mug._update_multiple({"name"})
        mock_get_name.assert_called_once()
        mock_update_info.assert_called_once_with(name="name")


async def test_mug_update_multiple_no_name(ember_mug: MockMug) -> None:
    led_colour = Colour(20, 55, 80)
    mock_get_name = AsyncMock(side_effect=BleakError)
    mock_get_led_colour = AsyncMock(return_value=led_colour)

    with (
        patch.multiple(ember_mug, get_name=mock_get_name),
        patch.multiple(ember_mug, get_led_colour=mock_get_led_colour),
        patch.object(ember_mug.data, "update_info") as mock_update_info,
    ):
        await ember_mug._update_multiple({"name", "led_colour"})
        mock_get_name.assert_called_once()
        mock_update_info.assert_called_once_with(led_colour=led_colour)


async def test_mug_update_queued_attributes(ember_mug: MockMug) -> None:
    mock_get_name = AsyncMock(return_value="name")

    with patch.multiple(ember_mug, get_name=mock_get_name):
        ember_mug._queued_updates = set()
        assert (await ember_mug.update_queued_attributes()) == []
        with patch.object(ember_mug.data, "update_info") as mock_update_info:
            ember_mug._queued_updates = {"name"}
            await ember_mug.update_queued_attributes()
            mock_update_info.assert_called_once_with(name="name")


async def test_mug_update_queued_attributes_partial_failure(ember_mug: MockMug) -> None:
    callback = Mock()
    ember_mug.register_callback(callback)
    ember_mug._queued_updates = {"battery", "liquid_level"}

    with patch.multiple(
        ember_mug,
        _ensure_connection=AsyncMock(),
        get_battery=AsyncMock(side_effect=BleakError),
        get_liquid_level=AsyncMock(return_value=30),
    ):
        changes = await ember_mug.update_queued_attributes()

    assert [change.attr for change in changes] == ["liquid_level"]
    assert ember_mug.data.liquid_level == 30
    assert ember_mug.data.battery is None
    callback.assert_called_once_with(ember_mug.data)


async def test_mug_update_queued_attributes_all_fail(ember_mug: MockMug) -> None:
    ember_mug._queued_updates = {"battery", "liquid_level"}

    with (
        patch.multiple(
            ember_mug,
            _ensure_connection=AsyncMock(),
            get_battery=AsyncMock(side_effect=BleakError),
            get_liquid_level=AsyncMock(side_effect=BleakError),
        ),
        pytest.raises(BleakError),
    ):
        await ember_mug.update_queued_attributes()


def test_mug_notify_callback(ember_mug: MockMug) -> None:
    gatt_char = AsyncMock()
    ember_mug._notify_callback(gatt_char, bytearray(b"\x01"))
    ember_mug._notify_callback(gatt_char, bytearray(b"\x02"))
    assert 2 in ember_mug._latest_events
    ember_mug._notify_callback(gatt_char, bytearray(b"\x04"))
    assert 4 in ember_mug._latest_events
    ember_mug._notify_callback(gatt_char, bytearray(b"\x05"))
    assert 5 in ember_mug._latest_events
    ember_mug._notify_callback(gatt_char, bytearray(b"\x06"))
    assert 6 in ember_mug._latest_events
    ember_mug._notify_callback(gatt_char, bytearray(b"\x07"))
    assert 7 in ember_mug._latest_events
    ember_mug._notify_callback(gatt_char, bytearray(b"\x08"))
    assert 8 in ember_mug._latest_events
    callback = Mock()
    second_callback = Mock()
    unregister = ember_mug.register_callback(callback)
    second_unregister = ember_mug.register_callback(second_callback)
    repeat_unregister = ember_mug.register_callback(callback)
    assert unregister is repeat_unregister
    assert unregister is not second_unregister

    assert callback in ember_mug._callbacks
    ember_mug._notify_callback(gatt_char, bytearray(b"\x09"))
    assert 9 in ember_mug._latest_events
    callback.assert_not_called()
    assert ember_mug._queued_updates == {
        "battery",
        "target_temp",
        "current_temp",
        "liquid_level",
        "liquid_state",
        "battery_voltage",
    }
    ember_mug._latest_events = {}
    ember_mug._notify_callback(gatt_char, bytearray(b"\x02"))
    callback.assert_called_once()
    callback.reset_mock()
    ember_mug._notify_callback(gatt_char, bytearray(b"\x02"))
    callback.assert_not_called()
    # Remove callback
    unregister()
    assert callback not in ember_mug._callbacks
