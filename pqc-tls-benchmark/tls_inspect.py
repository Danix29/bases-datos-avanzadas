"""Read the negotiated TLS 1.3 group of a real PostgreSQL connection.

PostgreSQL does not expose the group (pg_stat_ssl has no column for it), so a
loopback relay captures the cleartext ClientHello/ServerHello of a libpq session.
"""

import socket
import struct
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

X25519 = 0x001D
MLKEM = 0x11EC  # X25519MLKEM768
GROUP_NAMES = {X25519: "X25519", MLKEM: "X25519MLKEM768"}
HRR_RANDOM = bytes.fromhex("cf21ad74e59a6111be1d8c021e65b891c2a211167abb8c5e079e09e2c8a8339c")

_KEY_SHARE = 0x0033
_HANDSHAKE_RECORD = 22
_SSL_REQUEST = struct.pack("!II", 8, 80877103)
_CAPTURE_LIMIT = 16384


@dataclass(frozen=True)
class Handshake:
    offered: tuple[int, ...]
    negotiated: int
    hello_retry: bool
    client_hello_bytes: int
    server_hello_bytes: int


def _first_message(stream: bytes, expected_type: int) -> bytes:
    """Reassemble the first handshake message (header included) from TLS records."""
    buffer, offset = b"", 0
    while offset + 5 <= len(stream):
        kind, _, length = struct.unpack_from("!BHH", stream, offset)
        record = stream[offset + 5 : offset + 5 + length]
        if kind != _HANDSHAKE_RECORD or len(record) < length:
            break
        buffer += record
        offset += 5 + length
        if len(buffer) >= 4:
            total = 4 + int.from_bytes(buffer[1:4], "big")
            if len(buffer) >= total:
                if buffer[0] != expected_type:
                    break
                return buffer[:total]
    raise ValueError(f"no complete handshake message of type {expected_type}")


def _key_share(message: bytes, offset: int) -> bytes:
    end = offset + 2 + struct.unpack_from("!H", message, offset)[0]
    offset += 2
    while offset + 4 <= end:
        kind, length = struct.unpack_from("!HH", message, offset)
        if kind == _KEY_SHARE:
            return message[offset + 4 : offset + 4 + length]
        offset += 4 + length
    raise ValueError("hello without key_share extension")


def _offered_groups(hello: bytes) -> tuple[int, ...]:
    offset = 4 + 2 + 32
    offset += 1 + hello[offset]  # session id
    offset += 2 + struct.unpack_from("!H", hello, offset)[0]  # cipher suites
    offset += 1 + hello[offset]  # compression methods
    shares = _key_share(hello, offset)
    groups, position = [], 2
    while position + 4 <= len(shares):
        group, length = struct.unpack_from("!HH", shares, position)
        groups.append(group)
        position += 4 + length
    return tuple(groups)


def parse_handshake(sent: bytes, received: bytes) -> Handshake:
    """Parse both directions of a session, with or without the SSLRequest preamble."""
    if sent.startswith(_SSL_REQUEST):
        if not received.startswith(b"S"):
            raise ValueError("server refused TLS")
        sent, received = sent[len(_SSL_REQUEST) :], received[1:]
    client = _first_message(sent, 1)
    server = _first_message(received, 2)
    offset = 4 + 2 + 32
    offset += 1 + server[offset] + 2 + 1  # session id, cipher suite, compression
    share = _key_share(server, offset)
    return Handshake(
        offered=_offered_groups(client),
        negotiated=struct.unpack_from("!H", share)[0],
        hello_retry=server[6:38] == HRR_RANDOM,
        client_hello_bytes=len(client),
        server_hello_bytes=len(server),
    )


def _pump(source: socket.socket, sink: socket.socket, capture: bytearray) -> None:
    try:
        while chunk := source.recv(65536):
            if len(capture) < _CAPTURE_LIMIT:
                capture.extend(chunk)
            sink.sendall(chunk)
        sink.shutdown(socket.SHUT_WR)
    except OSError:
        pass  # peer closed first; whatever was captured is still parsed


@contextmanager
def relay(host: str, port: int) -> Iterator[tuple[int, bytearray, bytearray]]:
    """Forward one connection to host:port, yielding (local_port, sent, received)."""
    sent, received = bytearray(), bytearray()
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(10)

        def serve() -> None:
            try:
                client, _ = listener.accept()
                with client, socket.create_connection((host, port), timeout=10) as server:
                    upstream = threading.Thread(target=_pump, args=(client, server, sent))
                    upstream.start()
                    _pump(server, client, received)
                    upstream.join()
            except OSError:
                pass  # surfaces as a connection error or an empty capture

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        yield listener.getsockname()[1], sent, received
        thread.join(timeout=10)
