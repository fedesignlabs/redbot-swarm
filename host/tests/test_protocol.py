import unittest
from pathlib import Path

from redbot_swarm.protocol import (
    MAX_PACKET_FRAME_SIZE,
    MAX_PACKET_PAYLOAD_SIZE,
    PacketProtocolError,
    UartPacket,
    UartPacketFrameReader,
    decode_packet,
    encode_packet,
)
from redbot_swarm.uart import decode_health, decode_info, decode_snapshot


VECTOR_FILE = (
    Path(__file__).resolve().parents[2]
    / "protocol"
    / "uart_v1_test_vectors.tsv"
)


def _read_vectors():
    for line in VECTOR_FILE.read_text(encoding="ascii").splitlines():
        name, message_type, sequence, payload, frame = line.split("|")
        yield (
            name,
            UartPacket(
                int(message_type, 16),
                int(sequence, 16),
                b"" if payload == "-" else bytes.fromhex(payload),
            ),
            bytes.fromhex(frame),
        )


class UartPacketTests(unittest.TestCase):
    # Verifies: COM-002
    def test_shared_vectors_encode_and_decode(self) -> None:
        vectors = list(_read_vectors())
        self.assertEqual(len(vectors), 11)
        for name, packet, expected_frame in vectors:
            with self.subTest(vector=name):
                self.assertEqual(encode_packet(packet), expected_frame)
                self.assertEqual(decode_packet(expected_frame), packet)
                if name == "bench_snapshot":
                    snapshot = decode_snapshot(decode_packet(expected_frame))
                    self.assertEqual(snapshot.boot_id, 0x0123456789ABCDEF)
                    self.assertEqual(snapshot.snapshot_index, 767)
                    self.assertEqual(snapshot.button_count, 0x1234)
                    self.assertEqual(snapshot.range_status, "unknown")
                elif name == "bench_info":
                    info = decode_info(packet)
                    self.assertEqual(
                        (info.protocol_version, info.board, info.version),
                        (1, "pico2_w", "v0.2.0-1-g7b20b34"),
                    )
                elif name == "bench_health":
                    health = decode_health(packet)
                    self.assertEqual(health.uptime_ms, 0x00ABCDEF)
                    self.assertEqual(
                        (health.free_heap_bytes, health.min_free_heap_bytes),
                        (21504, 20480),
                    )
                    self.assertEqual(
                        (health.rx_invalid_frames, health.rx_overflows,
                         health.rx_unsupported),
                        (1, 0, 0x01020304),
                    )
                    self.assertEqual(health.stack_free_words, (300, 150, 180, 260))
                    self.assertEqual(health.task_age_ms, (1, 10, 95, 4999))

    def test_rejects_invalid_fields_and_payloads(self) -> None:
        invalid_packets = (
            UartPacket(-1, 0, b""),
            UartPacket(0, 256, b""),
            UartPacket(True, 0, b""),
            UartPacket(0, 0, b"x" * (MAX_PACKET_PAYLOAD_SIZE + 1)),
        )
        for packet in invalid_packets:
            with self.subTest(packet=packet):
                with self.assertRaises(PacketProtocolError):
                    encode_packet(packet)

    # Verifies: COM-001
    def test_rejects_truncated_corrupt_and_oversized_frames(self) -> None:
        valid = encode_packet(UartPacket(1, 2, b"payload"))
        corrupted = bytearray(valid)
        corrupted[-2] ^= 0x01
        invalid_frames = (
            b"",
            b"\x00",
            b"\x02\x00",
            valid[:-1],
            bytes(corrupted),
            valid[:-1] + b"\x00\x00",
            b"\x01" * MAX_PACKET_FRAME_SIZE + b"\x00",
        )
        for frame in invalid_frames:
            with self.subTest(frame=frame):
                with self.assertRaises(PacketProtocolError):
                    decode_packet(frame)

    # Verifies: COM-001
    def test_reader_handles_partial_frames_and_recovers_after_overflow(self) -> None:
        packet = UartPacket(0x82, 0x11, b"\x00telemetry")
        frame = encode_packet(packet)
        reader = UartPacketFrameReader()

        self.assertEqual(reader.feed(frame[:4]), ([], 0))
        self.assertEqual(
            reader.feed(
                frame[4:]
                + b"\x01" * MAX_PACKET_FRAME_SIZE
                + b"\x00"
                + frame
            ),
            ([packet, packet], 1),
        )


if __name__ == "__main__":
    unittest.main()
