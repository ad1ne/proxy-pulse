"""Asynchronous proxy checking engine."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyError, ProxyTimeoutError

from src.models import CheckResult, ProxyItem


DEFAULT_TARGET = "https://api.ipify.org?format=json"
GEO_URL = "https://ipapi.co/{ip}/country/"


class CheckError(RuntimeError):
    """Raised when the checker cannot start."""


async def detect_real_ip(target: str, timeout: float) -> str | None:
    """Fetch the machine's public IP without a proxy."""
    try:
        timeout_cfg = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
            async with session.get(_normalize_target(target)) as response:
                body = await response.text()
                if response.status >= 400:
                    return None
                return extract_ip(body)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return None


async def check_proxies(
    proxies: list[ProxyItem],
    target: str,
    timeout: float,
    threads: int,
    max_ping: float | None = None,
    on_result: Callable[[CheckResult], None] | None = None,
) -> list[CheckResult]:
    """Check proxies concurrently and optionally report results as they finish."""
    if threads < 1:
        raise CheckError("--threads must be at least 1")
    if timeout <= 0:
        raise CheckError("--timeout must be greater than 0")

    real_ip = await detect_real_ip(target, timeout)
    semaphore = asyncio.Semaphore(threads)
    results: list[CheckResult] = []

    async def bound(proxy: ProxyItem) -> CheckResult:
        async with semaphore:
            return await check_proxy(proxy, target, timeout, real_ip, max_ping)

    tasks = [asyncio.create_task(bound(proxy)) for proxy in proxies]
    try:
        for finished in asyncio.as_completed(tasks):
            result = await finished
            results.append(result)
            if on_result is not None:
                on_result(result)
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        raise
    return results


async def check_proxy(
    proxy: ProxyItem,
    target: str,
    timeout: float,
    real_ip: str | None,
    max_ping: float | None,
) -> CheckResult:
    """Probe a single proxy and measure latency to the target URL."""
    started = time.perf_counter()
    url = _normalize_target(target)
    try:
        connector = ProxyConnector.from_url(proxy.to_url())
        timeout_cfg = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout_cfg) as session:
            async with session.get(url, allow_redirects=True) as response:
                body = await response.text()
                latency_ms = (time.perf_counter() - started) * 1000
                if response.status >= 400:
                    return _dead(proxy, latency_ms, f"HTTP {response.status}")
                if max_ping is not None and latency_ms > max_ping:
                    return _dead(proxy, latency_ms, f"Latency {latency_ms:.0f} ms exceeds --max-ping")
                external_ip = extract_ip(body)
                country = await lookup_country(external_ip, timeout) if external_ip else None
                anonymous = _anonymity(real_ip, external_ip)
                error = None
                if anonymous is False:
                    error = "Real IP is visible through this proxy"
                return CheckResult(
                    proxy=proxy,
                    alive=True,
                    latency_ms=latency_ms,
                    external_ip=external_ip,
                    country=country,
                    error=error,
                    anonymous=anonymous,
                )
    except asyncio.TimeoutError:
        return _dead(proxy, _elapsed_ms(started), "Timeout")
    except ProxyTimeoutError:
        return _dead(proxy, _elapsed_ms(started), "Proxy timeout")
    except ProxyError as exc:
        return _dead(proxy, _elapsed_ms(started), f"Proxy error: {exc}")
    except aiohttp.ClientConnectorError as exc:
        return _dead(proxy, _elapsed_ms(started), f"Connection failed: {exc}")
    except aiohttp.ClientError as exc:
        return _dead(proxy, _elapsed_ms(started), f"HTTP client error: {exc}")
    except OSError as exc:
        return _dead(proxy, _elapsed_ms(started), f"Network error: {exc}")
    except Exception as exc:  # noqa: BLE001 - checker must never crash the run
        return _dead(proxy, _elapsed_ms(started), f"Unexpected error: {exc}")


async def lookup_country(ip: str, timeout: float) -> str | None:
    """Resolve a country code for an IP address. Failures are ignored."""
    try:
        timeout_cfg = aiohttp.ClientTimeout(total=min(timeout, 4.0))
        async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
            async with session.get(GEO_URL.format(ip=ip)) as response:
                if response.status >= 400:
                    return None
                text = (await response.text()).strip()
                if text and len(text) <= 3 and text.isalpha():
                    return text.upper()
                return None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return None


def extract_ip(body: str) -> str | None:
    """Extract an IP address from common checker responses."""
    text = body.strip()
    if not text:
        return None
    try:
        payload: Any = json.loads(text)
    except json.JSONDecodeError:
        payload = None

    candidates: list[str] = []
    if isinstance(payload, dict):
        for key in ("ip", "origin", "query"):
            value = payload.get(key)
            if isinstance(value, str):
                candidates.append(value)
    elif isinstance(payload, str):
        candidates.append(payload)
    else:
        candidates.append(text)

    for candidate in candidates:
        for part in candidate.replace(";", ",").split(","):
            token = part.strip()
            try:
                return str(ipaddress.ip_address(token))
            except ValueError:
                continue
    return None


def alive_results(results: list[CheckResult]) -> list[CheckResult]:
    return [item for item in results if item.alive]


def save_alive(results: list[CheckResult], path: Path) -> None:
    lines = [item.proxy.to_url() for item in alive_results(results)]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _normalize_target(target: str) -> str:
    value = target.strip().rstrip("/")
    if value in {"https://httpbin.org", "http://httpbin.org"}:
        return f"{value}/ip"
    if value in {"https://ipify.org", "http://ipify.org", "https://www.ipify.org"}:
        return "https://api.ipify.org?format=json"
    return target.strip()


def _anonymity(real_ip: str | None, external_ip: str | None) -> bool | None:
    if not real_ip or not external_ip:
        return None
    return real_ip != external_ip


def _dead(proxy: ProxyItem, latency_ms: float, error: str) -> CheckResult:
    return CheckResult(
        proxy=proxy,
        alive=False,
        latency_ms=latency_ms,
        external_ip=None,
        country=None,
        error=error,
        anonymous=None,
    )


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000

