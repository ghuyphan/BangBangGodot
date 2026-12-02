"""Shared primitives for the native wire format."""
import struct


def _frame_header(message_id: int, payload_size: int) -> bytes:
    return struct.pack('<HHI', payload_size + 8, message_id, 0)


def frame(message_id: int, payload: bytes = b'') -> bytes:
    return _frame_header(message_id, len(payload)) + payload


def validate_packets(packets):
    for message_id, payload in packets:
        _frame_header(message_id, len(payload))


def frame_packets(packets) -> bytes:
    return b''.join(frame(message_id, payload) for message_id, payload in packets)


def pstr(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<H", len(raw)) + raw


def unpad_request(payload: bytes, size: int) -> bytes:
    """Validate a fixed native body, allowing the stock client's zero padding."""
    padded_size = size + (-(size + 6) % 8)
    if len(payload) not in (size, padded_size) or any(payload[size:]):
        raise ValueError('Độ dài gói tin không hợp lệ.')
    return payload[:size]


def pop_frames(buf: bytearray) -> list[bytes]:
    out = []
    while len(buf) >= 4:
        if buf.startswith(b"<policy-file-request"):
            z = buf.find(b"\x00")
            if z < 0:
                break
            out.append(bytes(buf[: z + 1]))
            del buf[: z + 1]
            continue
        length = struct.unpack_from("<H", buf, 0)[0]
        if length < 4 or length > 1_000_000:
            del buf[0]
            continue
        if len(buf) < length:
            break
        out.append(bytes(buf[:length]))
        del buf[:length]
    return out
