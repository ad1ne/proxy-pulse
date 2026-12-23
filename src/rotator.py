"""Local HTTP proxy that rotates traffic across live upstream proxies."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterable
from urllib.parse import urlsplit

from python_socks.async_.asyncio import Proxy as SocksProxy
from rich.console import Console

from src.models import CheckResult, ProxyItem


console = Console()


class RotatorError(RuntimeError):
    """Raised when the local rotator cannot start or has no live proxies."""


class ProxyRotator:
    """Round-robin or fastest-first rotator with automatic dead-proxy removal."""

    def __init__(
        self,
        results: Iterable[CheckResult],
        strategy: str = "round-robin",
        timeout: float = 15.0,
    ) -> None:
        if strategy not in {"round-robin", "fastest"}:
            raise RotatorError("Strategy must be 'round-robin' or 'fastest'")
        self.strategy = strategy
        self.timeout = timeout
        self._pool = [item for item in results if item.alive]
        self._index = 0
        self._lock = asyncio.Lock()
        if not self._pool:
            raise RotatorError("No alive proxies available for rotation")

    @property
    def pool_size(self) -> int:
        return len(self._pool)

    async def pick(self) -> CheckResult:
        async with self._lock:
            if not self._pool:
                raise RotatorError("Proxy pool is empty")
            if self.strategy == "fastest":
                return min(self._pool, key=lambda item: item.latency_ms)
            item = self._pool[self._index % len(self._pool)]
            self._index += 1
            return item

    async def drop(self, proxy: ProxyItem, reason: str) -> None:
        async with self._lock:
            before = len(self._pool)
            self._pool = [item for item in self._pool if item.proxy.identity != proxy.identity]
            if len(self._pool) != before:
                console.print(
                    f"[yellow]Removed {proxy.display()} from pool[/yellow] ({reason}). "
                    f"{len(self._pool)} left."
                )


async def serve_rotator(
    results: list[CheckResult],
    host: str = "127.0.0.1",
    port: int = 8080,
    strategy: str = "round-robin",
    timeout: float = 15.0,
) -> None:
    """Start the local rotating proxy server and run until cancelled."""
    rotator = ProxyRotator(results, strategy=strategy, timeout=timeout)
    server = await asyncio.start_server(
        lambda reader, writer: _handle_client(reader, writer, rotator),
        host=host,
        port=port,
    )
    sockets = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
    console.print(
        f"[green]Rotator listening on {sockets}[/green] "
        f"strategy={strategy} pool={rotator.pool_size}"
    )
    async with server:
        await server.serve_forever()


async def _handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    rotator: ProxyRotator,
) -> None:
    peer = writer.get_extra_info("peername")
    try:
        header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=rotator.timeout)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        await _close_writer(writer)
        return

    try:
        method, target, version, headers = _parse_request(header_bytes)
    except ValueError:
        await _send_error(writer, 400, "Bad Request")
        return

    attempts = max(rotator.pool_size, 1)
    last_error = "No upstream proxy available"
    for _ in range(attempts):
        try:
            chosen = await rotator.pick()
        except RotatorError as exc:
            last_error = str(exc)
            break
        console.print(
            f"[cyan]{peer}[/cyan] {method} {target} -> {chosen.proxy.display()}"
        )
        try:
            if method.upper() == "CONNECT":
                await _handle_connect(reader, writer, chosen.proxy, target, rotator.timeout)
            else:
                await _handle_http(
                    reader,
                    writer,
                    chosen.proxy,
                    method,
                    target,
                    version,
                    headers,
                    rotator.timeout,
                )
            return
        except Exception as exc:  # noqa: BLE001 - rotate to the next proxy on any upstream failure
            last_error = str(exc)
            await rotator.drop(chosen.proxy, last_error)

    await _send_error(writer, 502, f"Bad Gateway: {last_error}")


async def _handle_connect(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    proxy: ProxyItem,
    target: str,
    timeout: float,
) -> None:
    host, port = _split_host_port(target, default_port=443)
    upstream_reader, upstream_writer = await _open_tunnel(proxy, host, port, timeout)
    client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await client_writer.drain()
    await _pipe_both(client_reader, client_writer, upstream_reader, upstream_writer)


async def _handle_http(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    proxy: ProxyItem,
    method: str,
    target: str,
    version: str,
    headers: list[tuple[str, str]],
    timeout: float,
) -> None:
    body = await _read_body(client_reader, headers, timeout)
    dest_host, dest_port, path = _http_destination(target, headers)

    if proxy.protocol in {"http", "https"}:
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(proxy.host, proxy.port),
            timeout=timeout,
        )
        request = _build_http_proxy_request(method, target, version, headers, body, proxy)
        upstream_writer.write(request)
        await upstream_writer.drain()
    else:
        upstream_reader, upstream_writer = await _open_tunnel(proxy, dest_host, dest_port, timeout)
        request = _build_origin_request(method, path, version, headers, body, dest_host)
        upstream_writer.write(request)
        await upstream_writer.drain()

    await _pipe_response(upstream_reader, client_writer)
    await _close_writer(upstream_writer)


async def _open_tunnel(
    proxy: ProxyItem,
    dest_host: str,
    dest_port: int,
    timeout: float,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if proxy.protocol in {"socks4", "socks5"}:
        socks = SocksProxy.from_url(proxy.to_url())
        sock = await asyncio.wait_for(socks.connect(dest_host, dest_port), timeout=timeout)
        return await asyncio.open_connection(sock=sock)

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy.host, proxy.port),
        timeout=timeout,
    )
    connect_target = f"{dest_host}:{dest_port}"
    lines = [
        f"CONNECT {connect_target} HTTP/1.1",
        f"Host: {connect_target}",
    ]
    auth = _basic_auth(proxy)
    if auth:
        lines.append(f"Proxy-Authorization: Basic {auth}")
    lines.append("")
    lines.append("")
    writer.write("\r\n".join(lines).encode("ascii"))
    await writer.drain()
    response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
    status_line = response.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
    if " 200 " not in f" {status_line} ":
        await _close_writer(writer)
        raise RotatorError(f"Upstream CONNECT failed: {status_line}")
    return reader, writer


async def _pipe_both(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
                await dst.drain()
        except (ConnectionError, asyncio.CancelledError, OSError):
            return
        finally:
            await _close_writer(dst)

    await asyncio.gather(
        copy(client_reader, upstream_writer),
        copy(upstream_reader, client_writer),
    )


async def _pipe_response(
    upstream_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
) -> None:
    try:
        while True:
            chunk = await upstream_reader.read(65536)
            if not chunk:
                break
            client_writer.write(chunk)
            await client_writer.drain()
    finally:
        await _close_writer(client_writer)


async def _read_body(
    reader: asyncio.StreamReader,
    headers: list[tuple[str, str]],
    timeout: float,
) -> bytes:
    length_value = _header(headers, "content-length")
    if not length_value:
        return b""
    try:
        length = int(length_value)
    except ValueError as exc:
        raise ValueError("Invalid Content-Length") from exc
    if length < 0:
        raise ValueError("Invalid Content-Length")
    if length == 0:
        return b""
    return await asyncio.wait_for(reader.readexactly(length), timeout=timeout)


def _parse_request(header_bytes: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    text = header_bytes.decode("latin1")
    lines = text.split("\r\n")
    if not lines or not lines[0]:
        raise ValueError("Empty request")
    parts = lines[0].split()
    if len(parts) != 3:
        raise ValueError("Invalid request line")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        if ":" not in line:
            raise ValueError("Invalid header")
        name, value = line.split(":", 1)
        headers.append((name.strip(), value.strip()))
    return parts[0], parts[1], parts[2], headers


def _http_destination(target: str, headers: list[tuple[str, str]]) -> tuple[str, int, str]:
    if target.startswith("http://") or target.startswith("https://"):
        parsed = urlsplit(target)
        if not parsed.hostname:
            raise ValueError("Request URL has no host")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return parsed.hostname, port, path
    host_header = _header(headers, "host")
    if not host_header:
        raise ValueError("Missing Host header")
    host, port = _split_host_port(host_header, default_port=80)
    return host, port, target or "/"


def _build_http_proxy_request(
    method: str,
    target: str,
    version: str,
    headers: list[tuple[str, str]],
    body: bytes,
    proxy: ProxyItem,
) -> bytes:
    absolute = target
    if not (target.startswith("http://") or target.startswith("https://")):
        host = _header(headers, "host") or ""
        absolute = f"http://{host}{target}"
    lines = [f"{method} {absolute} {version}"]
    for name, value in headers:
        if name.lower() in {"proxy-connection", "proxy-authorization"}:
            continue
        lines.append(f"{name}: {value}")
    auth = _basic_auth(proxy)
    if auth:
        lines.append(f"Proxy-Authorization: Basic {auth}")
    lines.append("")
    head = "\r\n".join(lines).encode("latin1") + b"\r\n"
    return head + body


def _build_origin_request(
    method: str,
    path: str,
    version: str,
    headers: list[tuple[str, str]],
    body: bytes,
    dest_host: str,
) -> bytes:
    lines = [f"{method} {path} {version}"]
    saw_host = False
    for name, value in headers:
        if name.lower() in {"proxy-connection", "proxy-authorization"}:
            continue
        if name.lower() == "host":
            saw_host = True
        lines.append(f"{name}: {value}")
    if not saw_host:
        lines.append(f"Host: {dest_host}")
    lines.append("")
    head = "\r\n".join(lines).encode("latin1") + b"\r\n"
    return head + body


def _split_host_port(value: str, default_port: int) -> tuple[str, int]:
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        if rest.startswith(":"):
            return host, int(rest[1:])
        return host, default_port
    if value.count(":") == 1:
        host, port = value.split(":")
        return host, int(port)
    return value, default_port


def _header(headers: list[tuple[str, str]], name: str) -> str | None:
    needle = name.lower()
    for key, value in headers:
        if key.lower() == needle:
            return value
    return None


def _basic_auth(proxy: ProxyItem) -> str | None:
    if proxy.username is None:
        return None
    token = f"{proxy.username}:{proxy.password or ''}".encode("utf-8")
    return base64.b64encode(token).decode("ascii")


async def _send_error(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    body = message.encode("utf-8")
    reason = "Bad Request" if status == 400 else "Bad Gateway"
    payload = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii") + body
    try:
        writer.write(payload)
        await writer.drain()
    except (ConnectionError, OSError):
        return
    finally:
        await _close_writer(writer)


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
        await writer.wait_closed()
    except (ConnectionError, OSError):
        return
