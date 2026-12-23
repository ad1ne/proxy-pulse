"""Data models for proxies and check results."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote


SUPPORTED_PROTOCOLS = ("http", "https", "socks4", "socks5")


@dataclass(frozen=True, slots=True)
class ProxyItem:
    """A single proxy endpoint parsed from the input list."""

    protocol: str
    host: str
    port: int
    username: str | None
    password: str | None
    raw: str

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def identity(self) -> tuple[str, str, int, str | None, str | None]:
        return (self.protocol, self.host, self.port, self.username, self.password)

    def to_url(self) -> str:
        """Return a URL suitable for aiohttp-socks and python-socks."""
        auth = ""
        if self.username is not None:
            user = quote(self.username, safe="")
            password = quote(self.password or "", safe="")
            auth = f"{user}:{password}@"
        scheme = "http" if self.protocol == "https" else self.protocol
        return f"{scheme}://{auth}{self.host}:{self.port}"

    def display(self) -> str:
        if self.username:
            return f"{self.protocol}://{self.username}:***@{self.host}:{self.port}"
        return f"{self.protocol}://{self.host}:{self.port}"


@dataclass(slots=True)
class CheckResult:
    """Outcome of a single proxy probe against the target URL."""

    proxy: ProxyItem
    alive: bool
    latency_ms: float
    external_ip: str | None
    country: str | None
    error: str | None
    anonymous: bool | None = None
