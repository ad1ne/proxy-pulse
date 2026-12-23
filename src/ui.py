"""Rich live table and progress UI for proxy checks."""

from __future__ import annotations

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table
from rich.text import Text

from src.models import CheckResult


console = Console()


class CheckUI:
    """Live table that updates as proxy checks complete."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.results: list[CheckResult] = []
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold]Checking proxies"),
            BarColumn(),
            TaskProgressColumn(),
            TextColumn("{task.completed}/{task.total}"),
        )
        self.task_id = self.progress.add_task("check", total=total)
        self.live = Live(self._render(), console=console, refresh_per_second=8)

    def __enter__(self) -> CheckUI:
        self.live.__enter__()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.live.__exit__(exc_type, exc, tb)

    def add_result(self, result: CheckResult) -> None:
        self.results.append(result)
        self.progress.update(self.task_id, completed=len(self.results))
        self.live.update(self._render())

    def print_summary(self) -> None:
        alive = [item for item in self.results if item.alive]
        leaked = [item for item in alive if item.anonymous is False]
        avg_ping = (
            sum(item.latency_ms for item in alive) / len(alive) if alive else 0.0
        )
        summary = Table.grid(padding=(0, 2))
        summary.add_row("Checked", str(len(self.results)))
        summary.add_row("Alive", f"[green]{len(alive)}[/green]")
        summary.add_row("Dead", f"[red]{len(self.results) - len(alive)}[/red]")
        summary.add_row("Average ping", f"{avg_ping:.0f} ms" if alive else "n/a")
        summary.add_row("Real IP visible", str(len(leaked)))
        console.print(Panel(summary, title="Summary", border_style="cyan"))

    def _render(self) -> Group:
        table = Table(expand=True)
        table.add_column("Proxy", overflow="fold")
        table.add_column("Protocol", width=10)
        table.add_column("Status", width=8)
        table.add_column("Latency (ms)", justify="right", width=14)
        table.add_column("External IP", overflow="fold")
        table.add_column("Country", width=8)

        visible = self.results[-18:]
        for item in visible:
            table.add_row(
                item.proxy.display(),
                item.proxy.protocol,
                _status_text(item),
                _latency_text(item),
                item.external_ip or "—",
                item.country or "—",
            )
        if not visible:
            table.add_row("…", "—", "WAIT", "—", "—", "—")
        return Group(self.progress, table)


def print_error(message: str) -> None:
    console.print(f"[red]{message}[/red]")


def print_info(message: str) -> None:
    console.print(message)


def _status_text(result: CheckResult) -> Text:
    if result.alive:
        return Text("ALIVE", style="bold green")
    return Text("DEAD", style="bold red")


def _latency_text(result: CheckResult) -> Text:
    value = f"{result.latency_ms:.0f}"
    if not result.alive:
        return Text(value, style="red")
    if result.latency_ms < 300:
        return Text(value, style="green")
    if result.latency_ms < 800:
        return Text(value, style="yellow")
    return Text(value, style="red")
