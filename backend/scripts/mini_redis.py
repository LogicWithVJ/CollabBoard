"""Lightweight pure-Python RESP2 Redis Pub/Sub + KV server for local Windows dev.

Supports PING, HELLO, CLIENT, QUIT, AUTH, SELECT, GET, SET, SETEX, DEL,
PUBLISH, SUBSCRIBE, UNSUBSCRIBE, PSUBSCRIBE, and PUNSUBSCRIBE so ``redis.asyncio``
can connect over real TCP sockets even without Docker or native redis-server.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import sys
import time
from dataclasses import dataclass, field

logger = logging.getLogger("mini_redis")


@dataclass
class MiniRedisState:
    kv: dict[str, tuple[str, float | None]] = field(default_factory=dict)
    channels: dict[str, set[asyncio.StreamWriter]] = field(default_factory=dict)
    patterns: dict[str, set[asyncio.StreamWriter]] = field(default_factory=dict)


def _encode_simple(text: str) -> bytes:
    return f"+{text}\r\n".encode("utf-8")


def _encode_error(text: str) -> bytes:
    return f"-ERR {text}\r\n".encode("utf-8")


def _encode_int(val: int) -> bytes:
    return f":{val}\r\n".encode("utf-8")


def _encode_bulk(val: str | None) -> bytes:
    if val is None:
        return b"$-1\r\n"
    raw = val.encode("utf-8")
    return f"${len(raw)}\r\n".encode("utf-8") + raw + b"\r\n"


def _encode_array(items: list[bytes]) -> bytes:
    return f"*{len(items)}\r\n".encode("utf-8") + b"".join(items)


async def _read_command(reader: asyncio.StreamReader) -> list[str] | None:
    line = await reader.readline()
    if not line:
        return None
    line_str = line.decode("utf-8", errors="replace").rstrip("\r\n")
    if not line_str:
        return []
    if line_str.startswith("*"):
        count = int(line_str[1:])
        args: list[str] = []
        for _ in range(count):
            len_line = await reader.readline()
            if not len_line:
                return None
            bulk_len = int(len_line.decode("utf-8").strip()[1:])
            if bulk_len == -1:
                args.append("")
                continue
            data = await reader.readexactly(bulk_len + 2)
            args.append(data[:-2].decode("utf-8", errors="replace"))
        return args
    return line_str.split()


async def _send(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(data)
    await writer.drain()


async def handle_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: MiniRedisState
) -> None:
    client_channels: set[str] = set()
    client_patterns: set[str] = set()
    try:
        while True:
            args = await _read_command(reader)
            if args is None:
                break
            if not args:
                continue
            cmd = args[0].upper()

            if cmd == "PING":
                msg = args[1] if len(args) > 1 else None
                await _send(writer, _encode_bulk(msg) if msg is not None else _encode_simple("PONG"))
            elif cmd == "HELLO":
                await _send(writer, _encode_error("unknown command 'HELLO'"))
            elif cmd in ("CLIENT", "SELECT", "AUTH"):
                await _send(writer, _encode_simple("OK"))
            elif cmd == "QUIT":
                await _send(writer, _encode_simple("OK"))
                break
            elif cmd == "GET" and len(args) >= 2:
                entry = state.kv.get(args[1])
                if entry is None:
                    await _send(writer, _encode_bulk(None))
                else:
                    val, exp = entry
                    if exp is not None and time.monotonic() > exp:
                        state.kv.pop(args[1], None)
                        await _send(writer, _encode_bulk(None))
                    else:
                        await _send(writer, _encode_bulk(val))
            elif cmd == "SET" and len(args) >= 3:
                exp = None
                if len(args) >= 5 and args[3].upper() == "EX":
                    exp = time.monotonic() + float(args[4])
                state.kv[args[1]] = (args[2], exp)
                await _send(writer, _encode_simple("OK"))
            elif cmd == "SETEX" and len(args) >= 4:
                exp = time.monotonic() + float(args[2])
                state.kv[args[1]] = (args[3], exp)
                await _send(writer, _encode_simple("OK"))
            elif cmd == "DEL":
                removed = sum(1 for k in args[1:] if state.kv.pop(k, None) is not None)
                await _send(writer, _encode_int(removed))
            elif cmd == "SUBSCRIBE":
                for ch in args[1:]:
                    state.channels.setdefault(ch, set()).add(writer)
                    client_channels.add(ch)
                    count = len(client_channels) + len(client_patterns)
                    await _send(
                        writer,
                        _encode_array([_encode_bulk("subscribe"), _encode_bulk(ch), _encode_int(count)]),
                    )
            elif cmd == "PSUBSCRIBE":
                for pat in args[1:]:
                    state.patterns.setdefault(pat, set()).add(writer)
                    client_patterns.add(pat)
                    count = len(client_channels) + len(client_patterns)
                    await _send(
                        writer,
                        _encode_array([_encode_bulk("psubscribe"), _encode_bulk(pat), _encode_int(count)]),
                    )
            elif cmd == "UNSUBSCRIBE":
                targets = args[1:] or list(client_channels)
                for ch in targets:
                    client_channels.discard(ch)
                    if ch in state.channels:
                        state.channels[ch].discard(writer)
                    count = len(client_channels) + len(client_patterns)
                    await _send(
                        writer,
                        _encode_array([_encode_bulk("unsubscribe"), _encode_bulk(ch), _encode_int(count)]),
                    )
            elif cmd == "PUNSUBSCRIBE":
                targets = args[1:] or list(client_patterns)
                for pat in targets:
                    client_patterns.discard(pat)
                    if pat in state.patterns:
                        state.patterns[pat].discard(writer)
                    count = len(client_channels) + len(client_patterns)
                    await _send(
                        writer,
                        _encode_array([_encode_bulk("punsubscribe"), _encode_bulk(pat), _encode_int(count)]),
                    )
            elif cmd == "PUBLISH" and len(args) >= 3:
                ch, payload = args[1], args[2]
                delivered = 0
                for sub_w in list(state.channels.get(ch, ())):
                    try:
                        await _send(
                            sub_w,
                            _encode_array([_encode_bulk("message"), _encode_bulk(ch), _encode_bulk(payload)]),
                        )
                        delivered += 1
                    except Exception:
                        state.channels[ch].discard(sub_w)
                for pat, writers in list(state.patterns.items()):
                    if fnmatch.fnmatchcase(ch, pat):
                        for sub_w in list(writers):
                            try:
                                await _send(
                                    sub_w,
                                    _encode_array(
                                        [
                                            _encode_bulk("pmessage"),
                                            _encode_bulk(pat),
                                            _encode_bulk(ch),
                                            _encode_bulk(payload),
                                        ]
                                    ),
                                )
                                delivered += 1
                            except Exception:
                                writers.discard(sub_w)
                await _send(writer, _encode_int(delivered))
            else:
                await _send(writer, _encode_error(f"unknown or unsupported command '{cmd}'"))
    except (asyncio.IncompleteReadError, ConnectionResetError):
        pass
    finally:
        for ch in client_channels:
            if ch in state.channels:
                state.channels[ch].discard(writer)
        for pat in client_patterns:
            if pat in state.patterns:
                state.patterns[pat].discard(writer)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def serve(host: str = "127.0.0.1", port: int = 6379) -> None:
    state = MiniRedisState()
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, state), host=host, port=port
    )
    addr = server.sockets[0].getsockname()
    logger.info("mini_redis listening on %s:%s", addr[0], addr[1])
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 6379
    try:
        asyncio.run(serve(port=port))
    except KeyboardInterrupt:
        pass
