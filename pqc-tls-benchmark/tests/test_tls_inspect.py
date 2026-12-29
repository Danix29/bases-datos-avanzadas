import struct

import pytest

from tls_inspect import HRR_RANDOM, MLKEM, X25519, parse_handshake

SSL_REQUEST = struct.pack("!II", 8, 80877103)


def extension(kind: int, body: bytes) -> bytes:
    return struct.pack("!HH", kind, len(body)) + body


def message(kind: int, body: bytes) -> bytes:
    return bytes([kind]) + len(body).to_bytes(3, "big") + body


def records(payload: bytes, size: int = 16384) -> bytes:
    chunks = [payload[i : i + size] for i in range(0, len(payload), size)]
    return b"".join(struct.pack("!BHH", 22, 0x0303, len(c)) + c for c in chunks)


def client_hello(shares: dict[int, int]) -> bytes:
    entries = b"".join(struct.pack("!HH", g, n) + bytes(n) for g, n in shares.items())
    exts = extension(0, b"xx") + extension(0x33, struct.pack("!H", len(entries)) + entries)
    body = (
        b"\x03\x03" + bytes(32) + b"\x00" + struct.pack("!H", 2) + b"\x13\x01"
        + b"\x01\x00" + struct.pack("!H", len(exts)) + exts
    )
    return message(1, body)


def server_hello(share: bytes, random: bytes = bytes(32)) -> bytes:
    exts = extension(0x2B, b"\x03\x04") + extension(0x33, share)
    body = b"\x03\x03" + random + b"\x00\x13\x01\x00" + struct.pack("!H", len(exts)) + exts
    return message(2, body)


def share(group: int, size: int) -> bytes:
    return struct.pack("!HH", group, size) + bytes(size)


def test_reads_offered_and_negotiated_groups() -> None:
    sent = SSL_REQUEST + records(client_hello({MLKEM: 1216, X25519: 32}))
    received = b"S" + records(server_hello(share(MLKEM, 1120)))
    result = parse_handshake(sent, received)
    assert result.offered == (MLKEM, X25519)
    assert result.negotiated == MLKEM
    assert result.hello_retry is False
    assert result.client_hello_bytes > 1216


def test_direct_tls_without_ssl_request() -> None:
    sent = records(client_hello({X25519: 32}))
    received = records(server_hello(share(X25519, 32)))
    assert parse_handshake(sent, received).negotiated == X25519


def test_message_split_across_records() -> None:
    sent = SSL_REQUEST + records(client_hello({MLKEM: 1216}), size=100)
    received = b"S" + records(server_hello(share(MLKEM, 1120)), size=100)
    assert parse_handshake(sent, received).negotiated == MLKEM


def test_detects_hello_retry_request() -> None:
    sent = SSL_REQUEST + records(client_hello({X25519: 32}))
    received = b"S" + records(server_hello(struct.pack("!H", MLKEM), HRR_RANDOM))
    result = parse_handshake(sent, received)
    assert result.hello_retry is True
    assert result.negotiated == MLKEM


@pytest.mark.parametrize("received", [b"", b"N", b"S\x16\x03", b"S\x15\x03\x03\x00\x02\x02\x28"])
def test_incomplete_or_refused_handshake_is_an_error(received: bytes) -> None:
    with pytest.raises(ValueError):
        parse_handshake(SSL_REQUEST + records(client_hello({X25519: 32})), received)
