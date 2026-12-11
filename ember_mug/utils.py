"""Helpful utils for processing mug data."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from bleak.exc import BleakError

from ember_mug.consts import (
    EMBER_BLE_SIG,
    MUG_3_GENERATION,
    TESTING_BLE_SIG,
    TRAVEL_MUG_SERVICE_UUIDS,
    DeviceColour,
    DeviceModel,
)

if TYPE_CHECKING:
    from bleak import BleakClient
    from bleak.backends.scanner import AdvertisementData

    from ember_mug.data import ModelInfo

logger = logging.getLogger(__name__)

_COMPACT_MAC_REGEX = re.compile(r"^[0-9A-Fa-f]{12}$")
_SEPARATED_MAC_REGEX = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")


def decode_byte_string(data: bytes | bytearray) -> str:
    """Convert bytes to text as Ember expects."""
    if not data:
        return ""
    with contextlib.suppress(ValueError):
        b64_as_str = base64.encodebytes(data).decode()
        return re.sub("[\r\n]", "", b64_as_str)
    logger.warning('Failed to decode bytes "%s". Forcing to string.', data)
    return str(data)


def encode_byte_string(data: str) -> bytes:
    """Encode string from Ember Mug."""
    return re.sub(b"[\r\n]", b"", base64.encodebytes(data.encode()))


def mac_to_bytes(mac: str | bytes) -> bytes:
    """Convert a BLE MAC address to six raw bytes."""
    if isinstance(mac, bytes):
        if len(mac) != 6:
            msg = "MAC address bytes must be exactly 6 bytes"
            raise ValueError(msg)
        return mac

    compact_mac = mac.replace(":", "").replace("-", "")
    if not _COMPACT_MAC_REGEX.fullmatch(compact_mac) or (
        not _SEPARATED_MAC_REGEX.fullmatch(mac) and not _COMPACT_MAC_REGEX.fullmatch(mac)
    ):
        msg = f"Expected a six-byte BLE MAC address, got {mac!r}"
        raise ValueError(msg)
    return bytes.fromhex(compact_mac)


def generate_udsk(mac: str | bytes) -> bytes:
    """Generate the Ember app UDSK from a six-byte BLE MAC address."""
    mac_bytes = mac_to_bytes(mac)
    mixed = bytes(
        [
            mac_bytes[0],
            mac_bytes[0] ^ mac_bytes[1],
            mac_bytes[1] ^ mac_bytes[2],
            mac_bytes[2] ^ mac_bytes[3],
            mac_bytes[3] ^ mac_bytes[4],
            mac_bytes[4] ^ mac_bytes[5],
            mac_bytes[5],
        ],
    )
    return hashlib.sha256(mixed).digest()[19:32] + mixed


def verify_udsk(mac: str | bytes, udsk: bytes | bytearray) -> bool:
    """Verify a UDSK value matches the BLE MAC-derived Ember UDSK."""
    return bytes(udsk) == generate_udsk(mac)


def bytes_to_little_int(data: bytearray | bytes) -> int:
    """Convert bytes to little int."""
    return int.from_bytes(data, byteorder="little", signed=False)


def bytes_to_big_int(data: bytearray | bytes, signed: bool = False) -> int:
    """Convert bytes to big int."""
    return int.from_bytes(data, byteorder="big", signed=signed)


def convert_temp_to_fahrenheit(temp: float) -> float:
    """Convert to fahrenheit."""
    return (temp * 9 / 5) + 32


def convert_temp_to_celsius(temp: float) -> float:
    """Convert to Celsius."""
    return (temp - 32) * 5 / 9


def temp_from_bytes(temp_bytes: bytearray) -> float:
    """Get temperature from bytearray."""
    return float(bytes_to_little_int(temp_bytes)) * 0.01


def encode_date_time(date_time: datetime) -> bytes:
    """Encode datetime with timezone as the mug expects."""
    offset_hours = 0
    if offset := date_time.utcoffset():
        offset_hours = int(offset.total_seconds() / 60 / 60)

    timestamp = int(date_time.timestamp())
    timestamp_bytes = timestamp.to_bytes(4, byteorder="little", signed=False)
    offset_byte = offset_hours.to_bytes(1, byteorder="big", signed=True)

    return timestamp_bytes + offset_byte


def decode_date_time(data: bytes | bytearray) -> datetime:
    """Extract date time with timezone from bytes."""
    timestamp = int.from_bytes(data[:4], "little", signed=False)
    utc_datetime = datetime.fromtimestamp(timestamp, UTC)

    # Unset value in the mug seems to be 0x80
    if (offset_bytes := data[4:5]) and offset_bytes == b"\x80":
        return utc_datetime

    offset_hours = int.from_bytes(offset_bytes, "little", signed=True)
    local_timezone = timezone(timedelta(hours=offset_hours))
    return utc_datetime.astimezone(local_timezone)


def get_colour_from_int(colour_id: int) -> DeviceColour | None:  # noqa: PLR0911
    """Extrapolate device colour from integer in advertiser data."""
    if colour_id in (-127, -63, 1, 14, 65):
        return DeviceColour.BLACK
    if colour_id in (-126, -62, 2, 130):
        return DeviceColour.WHITE
    if colour_id in (-120, -117, -63, -56, -53, 8, 11):
        return DeviceColour.RED
    if colour_id in (-131, -125, -61, 3, 51, 83):
        return DeviceColour.COPPER
    if colour_id in (-124, -60):
        return DeviceColour.ROSE_GOLD
    if colour_id in (-123, -59):
        return DeviceColour.STAINLESS_STEEL
    return {
        -51: DeviceColour.SANDSTONE,
        -52: DeviceColour.SAGE_GREEN,
        -55: DeviceColour.GREY,
        -57: DeviceColour.BLUE,
        -122: DeviceColour.GOLD,
    }.get(colour_id)


def get_model_from_single_int_and_services(  # noqa PLR0911
    model_id: int,
    service_uuids: list[str],
) -> DeviceModel | None:
    """Extrapolate device model from integer in advertiser data."""
    if set(TRAVEL_MUG_SERVICE_UUIDS).intersection(service_uuids):
        return DeviceModel.TRAVEL_MUG_12_OZ
    if model_id in (1, 2, 3):
        return DeviceModel.MUG_1_10_OZ
    if model_id == 65:
        return DeviceModel.MUG_1_14_OZ
    if model_id in (-51, -59, -63, -61, -62, 120):
        return DeviceModel.MUG_2_14_OZ
    if model_id == -60:
        return DeviceModel.CUP_6_OZ
    if model_id in (-127, -126, -125, -124, -123, -122, -120, -117, -57, -56, -55, -53, -52, 83, 131):
        return DeviceModel.MUG_2_10_OZ
    return None


def get_model_from_id_and_gen(model_id: int, generation: int) -> DeviceModel | None:  # noqa: PLR0911
    """Extract model from identifier in advertiser data."""
    # Mug 3 (2025) advertises generation 5 with the same model ids (1/2) as the Mug 1/2.
    # Matched exactly so unknown future generations keep the previous behaviour.
    if model_id == 1 and generation == MUG_3_GENERATION:
        return DeviceModel.MUG_3_10_OZ
    if model_id == 2 and generation == MUG_3_GENERATION:
        return DeviceModel.MUG_3_14_OZ
    if model_id == 1:
        return DeviceModel.MUG_1_10_OZ if generation < 2 else DeviceModel.MUG_2_10_OZ
    if model_id in (2, 120):
        return DeviceModel.MUG_1_14_OZ if generation < 2 else DeviceModel.MUG_2_14_OZ
    if model_id == 3:
        return DeviceModel.TRAVEL_MUG_12_OZ
    if model_id == 8:
        return DeviceModel.CUP_6_OZ
    if model_id == 9:
        return DeviceModel.TUMBLER_16_OZ
    return None


def guess_model_from_name(name: str | None) -> DeviceModel | None:
    """Guess model from BLE name."""
    if not name:
        return None
    if "Travel" in name:
        return DeviceModel.TRAVEL_MUG_12_OZ
    if "Cup" in name:
        return DeviceModel.CUP_6_OZ
    return DeviceModel.UNKNOWN_DEVICE


def get_model_info_from_advertiser_data(advertisement: AdvertisementData) -> ModelInfo:
    """Extract model info from manufacturer data in advertiser data."""
    from ember_mug.data import ModelInfo  # noqa: PLC0415

    manufacturer_data = advertisement.manufacturer_data

    model_data = manufacturer_data.get(EMBER_BLE_SIG, manufacturer_data.get(TESTING_BLE_SIG, None))
    if model_data is not None:
        if len(model_data) < 4:
            model_id = bytes_to_big_int(model_data, signed=True)
            return ModelInfo(
                get_model_from_single_int_and_services(model_id, advertisement.service_uuids),
                get_colour_from_int(model_id),
            )
        model_id, generation, colour_id = model_data[1:4]
        return ModelInfo(
            get_model_from_id_and_gen(model_id, generation),
            get_colour_from_int(colour_id),
        )
    logger.debug(
        "Unable to reliably determine model info from advertiser data.Falling back to guessing based on name.",
    )
    return ModelInfo(guess_model_from_name(advertisement.local_name))


async def discover_services(client: BleakClient) -> dict[str, Any]:
    """Log all services and all values for debugging/development."""
    logger.info("Logging all services that were discovered")
    services: dict[str, Any] = {}
    for service in client.services:
        logger.debug("[Service] %s: %s", service.uuid, service.description)
        characteristics: dict[str, Any] = {}
        services[service.uuid] = {
            "uuid": service.uuid,
            "characteristics": characteristics,
        }
        for characteristic in service.characteristics:
            value: bytes | BleakError | None = None
            if "read" in characteristic.properties:
                try:
                    value = bytes(await client.read_gatt_char(characteristic.uuid))
                except BleakError as e:
                    value = e
            logger.debug(
                "\t[Characteristic] %s: %s | Description: %s | Value: '%s'",
                characteristic.uuid,
                ",".join(characteristic.properties),
                characteristic.description,
                value,
            )
            descriptors: list[dict[str, Any]] = []
            characteristics[characteristic.uuid] = {
                "uuid": characteristic.uuid,
                "properties": characteristic.properties,
                "value": value,
                "descriptors": descriptors,
            }
            for descriptor in characteristic.descriptors:
                try:
                    value = bytes(await client.read_gatt_descriptor(descriptor.handle))
                except BleakError as e:
                    value = e
                logger.debug(
                    "\t\t[Descriptor] %s: Handle: %s | Value: '%s'",
                    descriptor.uuid,
                    descriptor.handle,
                    value,
                )
                descriptors.append(
                    {
                        "uuid": descriptor.uuid,
                        "handle": descriptor.handle,
                        "value": value,
                    },
                )
    return services
