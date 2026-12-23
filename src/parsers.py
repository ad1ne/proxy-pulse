"""Parse proxy lists from text files."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from src.models import SUPPORTED_PROTOCOLS, ProxyItem


_HOST_PORT = re.compile(
    r"^(?P<host>\[[0-9a-fA-F:.]+\]|[^:\s]+):(?P<port>\d{1,5})$"
)
_AUTH_HOST_PORT = re.compile(
    r"^(?P<user>[^:@\s]+):(?P<password>[^@\s]*)@(?P<host>\[[0-9a-fA-F:.]+\]|[^:\s]+):(?P<port>\d{1,5})$"
)


class ParseError(ValueError):
    """Raised when a proxy line cannot be parsed."""


def load_proxies(path: Path, probe_bare: bool = True) -> list[ProxyItem]:
    """Load, parse and deduplicate proxies from a text file."""
    if not path.exists():
        raise FileNotFoundError(f"Proxy list not found: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"Proxy list is not a file: {path}")

    items: list[ProxyItem] = []
    seen: set[tuple[str, str, int, str | None, str | None]] = set()

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise OSError(f"Cannot read proxy list {path}: {exc}") from exc

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw_line)
        if not line:
            continue
        try:
            parsed = parse_proxy_line(line, probe_bare=probe_bare)
        except ParseError as exc:
            raise ParseError(f"{path}:{line_no}: {exc}") from exc
        for item in parsed:
            if item.identity in seen:
                continue
            seen.add(item.identity)
            items.append(item)

    if not items:
        raise ParseError(f"No valid proxies found in {path}")
    return items


def parse_proxy_line(line: str, probe_bare: bool = True) -> list[ProxyItem]:
    """Parse one proxy line into one or more ProxyItem objects."""
    value = line.strip()
    if "://" in value:
        return [_parse_url(value)]

    auth_match = _AUTH_HOST_PORT.match(value)
    if auth_match:
        return [
            _build_item(
                protocol="http",
                host=auth_match.group("host"),
                port=auth_match.group("port"),
                username=auth_match.group("user"),
                password=auth_match.group("password"),
                raw=value,
            )
        ]

    host_match = _HOST_PORT.match(value)
    if host_match:
        protocols = ("http", "socks5") if probe_bare else ("http",)
        return [
            _build_item(
                protocol=protocol,
                host=host_match.group("host"),
                port=host_match.group("port"),
                username=None,
                password=None,
                raw=value,
            )
            for protocol in protocols
        ]

    raise ParseError(f"Unsupported proxy format: {value}")


def _parse_url(value: str) -> ProxyItem:
    parsed = urlparse(value)
    protocol = _normalize_protocol(parsed.scheme)
    if not parsed.hostname or parsed.port is None:
        raise ParseError(f"URL must include host and port: {value}")
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    return _build_item(
        protocol=protocol,
        host=parsed.hostname,
        port=str(parsed.port),
        username=username,
        password=password,
        raw=value,
    )


def _build_item(
    protocol: str,
    host: str,
    port: str,
    username: str | None,
    password: str | None,
    raw: str,
) -> ProxyItem:
    clean_host = host.strip("[]")
    if not clean_host:
        raise ParseError("Host is empty")
    try:
        port_number = int(port)
    except ValueError as exc:
        raise ParseError(f"Invalid port: {port}") from exc
    if port_number < 1 or port_number > 65535:
        raise ParseError(f"Port out of range: {port_number}")
    return ProxyItem(
        protocol=_normalize_protocol(protocol),
        host=clean_host,
        port=port_number,
        username=username,
        password=password,
        raw=raw,
    )


def _normalize_protocol(protocol: str) -> str:
    value = protocol.lower().strip()
    aliases = {
        "socks5h": "socks5",
        "socks4a": "socks4",
        "http": "http",
        "https": "https",
        "socks4": "socks4",
        "socks5": "socks5",
    }
    if value not in aliases:
        raise ParseError(f"Unsupported protocol: {protocol}")
    normalized = aliases[value]
    if normalized not in SUPPORTED_PROTOCOLS:
        raise ParseError(f"Unsupported protocol: {protocol}")
    return normalized


def _strip_comment(line: str) -> str:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return ""
    if " #" in stripped:
        stripped = stripped.split(" #", 1)[0].strip()
    return stripped
