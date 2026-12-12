from __future__ import annotations

from dataclasses import dataclass

MAX_PACKET_PAYLOAD_SIZE = 56
MAX_PACKET_FRAME_SIZE = 64
PACKET_HEADER_SIZE = 3
PACKET_CRC_SIZE = 2


class PacketProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class UartPacket:
    message_type: int
    sequence: int
    payload: bytes


def _validate_byte(value: int, field: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= 0xFF
    ):
        raise PacketProtocolError(f"{field} must be an unsigned byte")


def _crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for value in data:
        crc ^= value << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _cobs_encode(data: bytes) -> bytes:
    encoded = bytearray([0])
    code_index = 0
    code = 1

    for value in data:
        if value == 0:
            encoded[code_index] = code
            code_index = len(encoded)
            encoded.append(0)
            code = 1
        else:
            encoded.append(value)
            code += 1
            if code == 0xFF:
                encoded[code_index] = code
                code_index = len(encoded)
                encoded.append(0)
                code = 1

    encoded[code_index] = code
    return bytes(encoded)


def _cobs_decode(data: bytes) -> bytes:
    decoded = bytearray()
    index = 0

    while index < len(data):
        code = data[index]
        index += 1
        if code == 0:
            raise PacketProtocolError("COBS frame contains an embedded delimiter")

        copy_length = code - 1
        end = index + copy_length
        if end > len(data):
            raise PacketProtocolError("COBS block exceeds frame length")
        if 0 in data[index:end]:
            raise PacketProtocolError("COBS block contains a zero byte")
        decoded.extend(data[index:end])
        index = end

        if code != 0xFF and index < len(data):
            decoded.append(0)

    return bytes(decoded)


def encode_packet(packet: UartPacket) -> bytes:
    if not isinstance(packet, UartPacket):
        raise PacketProtocolError("packet must be a UartPacket")
    _validate_byte(packet.message_type, "message_type")
    _validate_byte(packet.sequence, "sequence")
    if not isinstance(packet.payload, bytes):
        raise PacketProtocolError("payload must be bytes")
    if len(packet.payload) > MAX_PACKET_PAYLOAD_SIZE:
        raise PacketProtocolError("payload exceeds maximum packet size")

    body = bytes(
        (packet.message_type, packet.sequence, len(packet.payload))
    ) + packet.payload
    crc = _crc16_ccitt(body)
    frame = _cobs_encode(body + bytes((crc & 0xFF, crc >> 8))) + b"\x00"
    if len(frame) > MAX_PACKET_FRAME_SIZE:
        raise PacketProtocolError("encoded packet exceeds maximum frame size")
    return frame


def decode_packet(frame: bytes) -> UartPacket:
    if not isinstance(frame, bytes):
        raise PacketProtocolError("frame must be bytes")
    if not 2 <= len(frame) <= MAX_PACKET_FRAME_SIZE or frame[-1] != 0:
        raise PacketProtocolError("frame must be bounded and zero-terminated")

    decoded = _cobs_decode(frame[:-1])
    if len(decoded) < PACKET_HEADER_SIZE + PACKET_CRC_SIZE:
        raise PacketProtocolError("decoded packet is shorter than its header")

    message_type, sequence, payload_length = decoded[:PACKET_HEADER_SIZE]
    if payload_length > MAX_PACKET_PAYLOAD_SIZE:
        raise PacketProtocolError("payload exceeds maximum packet size")
    body_length = PACKET_HEADER_SIZE + payload_length
    if len(decoded) != body_length + PACKET_CRC_SIZE:
        raise PacketProtocolError("decoded packet length does not match header")

    body = decoded[:body_length]
    received_crc = decoded[body_length] | (decoded[body_length + 1] << 8)
    if received_crc != _crc16_ccitt(body):
        raise PacketProtocolError("packet CRC16 mismatch")

    return UartPacket(
        message_type,
        sequence,
        decoded[PACKET_HEADER_SIZE:body_length],
    )


class UartPacketFrameReader:
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._discarding = False

    def feed(self, data: bytes) -> tuple[list[UartPacket], int]:
        packets = []
        invalid_count = 0

        for value in data:
            if value == 0:
                if self._discarding:
                    invalid_count += 1
                elif self._buffer:
                    try:
                        packets.append(decode_packet(bytes(self._buffer) + b"\x00"))
                    except PacketProtocolError:
                        invalid_count += 1
                self._buffer.clear()
                self._discarding = False
                continue

            if self._discarding:
                continue
            if len(self._buffer) >= MAX_PACKET_FRAME_SIZE - 1:
                self._discarding = True
                continue
            self._buffer.append(value)

        return packets, invalid_count
