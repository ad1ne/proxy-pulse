"""CLI entry point for proxy-pulse."""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer

from src.checker import DEFAULT_TARGET, CheckError, alive_results, check_proxies, save_alive
from src.models import CheckResult
from src.parsers import ParseError, load_proxies
from src.rotator import RotatorError, serve_rotator
from src.ui import CheckUI, print_error, print_info


app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Check proxy servers, measure latency and rotate local traffic.",
)


@app.command()
def check(
    file: Path = typer.Option(..., "--file", "-f", exists=True, readable=True, help="Proxy list file."),
    target: str = typer.Option(DEFAULT_TARGET, "--target", "-t", help="URL used to probe each proxy."),
    timeout: float = typer.Option(8.0, "--timeout", help="Per-proxy timeout in seconds."),
    threads: int = typer.Option(50, "--threads", "-c", help="Maximum concurrent checks."),
    max_ping: float | None = typer.Option(None, "--max-ping", help="Mark proxies slower than this as dead."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Write alive proxies to this file."),
    probe_bare: bool = typer.Option(
        True,
        "--probe-bare/--http-only-bare",
        help="Treat host:port lines as both HTTP and SOCKS5.",
    ),
) -> None:
    """Check proxies from a file and print a live result table."""
    try:
        results = asyncio.run(
            _run_check(
                file=file,
                target=target,
                timeout=timeout,
                threads=threads,
                max_ping=max_ping,
                probe_bare=probe_bare,
            )
        )
    except (ParseError, CheckError, OSError) as exc:
        print_error(str(exc))
        raise typer.Exit(code=1) from exc

    if output is not None:
        save_alive(results, output)
        print_info(f"Saved {len(alive_results(results))} alive proxies to {output}")


@app.command()
def serve(
    file: Path = typer.Option(..., "--file", "-f", exists=True, readable=True, help="Proxy list file."),
    target: str = typer.Option(DEFAULT_TARGET, "--target", "-t", help="URL used to probe each proxy."),
    timeout: float = typer.Option(8.0, "--timeout", help="Per-proxy timeout in seconds."),
    threads: int = typer.Option(50, "--threads", "-c", help="Maximum concurrent checks."),
    max_ping: float | None = typer.Option(None, "--max-ping", help="Ignore proxies slower than this."),
    port: int = typer.Option(8080, "--port", help="Local rotator port."),
    strategy: str = typer.Option("round-robin", "--strategy", help="round-robin or fastest."),
    probe_bare: bool = typer.Option(
        True,
        "--probe-bare/--http-only-bare",
        help="Treat host:port lines as both HTTP and SOCKS5.",
    ),
) -> None:
    """Check a proxy list, keep alive nodes and start the local rotator."""
    try:
        results = asyncio.run(
            _run_check(
                file=file,
                target=target,
                timeout=timeout,
                threads=threads,
                max_ping=max_ping,
                probe_bare=probe_bare,
            )
        )
        alive = alive_results(results)
        if not alive:
            print_error("No alive proxies found, rotator was not started.")
            raise typer.Exit(code=1)
        print_info(f"Starting rotator with {len(alive)} alive proxies on 127.0.0.1:{port}")
        asyncio.run(
            serve_rotator(
                alive,
                host="127.0.0.1",
                port=port,
                strategy=strategy,
                timeout=max(timeout, 15.0),
            )
        )
    except (ParseError, CheckError, RotatorError, OSError) as exc:
        print_error(str(exc))
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        print_info("Rotator stopped.")


async def _run_check(
    file: Path,
    target: str,
    timeout: float,
    threads: int,
    max_ping: float | None,
    probe_bare: bool,
) -> list[CheckResult]:
    proxies = load_proxies(file, probe_bare=probe_bare)
    print_info(f"Loaded {len(proxies)} proxies from {file}")
    with CheckUI(total=len(proxies)) as ui:
        results = await check_proxies(
            proxies,
            target=target,
            timeout=timeout,
            threads=threads,
            max_ping=max_ping,
            on_result=ui.add_result,
        )
    ui.print_summary()
    return results


if __name__ == "__main__":
    app()
