"""Command line: ``burstgate run | verify | status | demo``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from . import __version__
from .data import DataError
from .gate import GateFailure
from .ledger import Ledger
from .pipeline import DEFAULT_SENDER, RunConfig, execute, prepare
from .transport import from_spec
from .weeks import IsoWeek

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Burst weekly store P&L packs, gated by a re-read of every rendered file.",
)

Week = Annotated[str, typer.Option("--week", help="Report week, e.g. 2026-W47.")]
Roster = Annotated[Path, typer.Option("--roster", help="Roster CSV with effective-dated scopes.")]
Facts = Annotated[Path, typer.Option("--facts", help="P&L fact CSV.")]
Template = Annotated[Path, typer.Option("--template", help="Analyst template workbook.")]
StoresOpt = Annotated[
    Path | None, typer.Option("--stores", help="Store master CSV (default: stores.csv by roster).")
]
Workdir = Annotated[Path, typer.Option("--workdir", help="Where packs and the ledger live.")]
RunIdOpt = Annotated[str | None, typer.Option("--run-id", help="Default: week plus input hash.")]


def _config(
    week: str,
    roster: Path,
    facts: Path,
    stores: Path | None,
    template: Path,
    workdir: Path,
    run_id: str | None,
    sender: str = DEFAULT_SENDER,
) -> RunConfig:
    try:
        parsed = IsoWeek.parse(week)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    return RunConfig(
        week=parsed,
        roster=roster,
        facts=facts,
        stores=stores or roster.parent / "stores.csv",
        template=template,
        workdir=workdir,
        run_id=run_id,
        sender=sender,
    )


def _data_error(exc: DataError) -> typer.Exit:
    for line in exc.errors:
        typer.echo(f"validation failed: {line}", err=True)
    typer.echo("nothing rendered, 0 sent", err=True)
    return typer.Exit(1)


@app.command()
def run(
    week: Week,
    roster: Roster,
    facts: Facts,
    template: Template,
    transport: Annotated[str, typer.Option("--transport", help="file:DIR or smtp.")],
    stores: StoresOpt = None,
    workdir: Workdir = Path("burstgate-work"),
    run_id: RunIdOpt = None,
    sender: Annotated[str, typer.Option("--sender")] = DEFAULT_SENDER,
) -> None:
    """Render and verify every pack, then send. Resumes a run with the same inputs."""
    cfg = _config(week, roster, facts, stores, template, workdir, run_id, sender)
    try:
        target = from_spec(transport)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    try:
        with Ledger(workdir / "ledger.sqlite") as ledger:
            result = execute(cfg, target, ledger)
    except DataError as exc:
        raise _data_error(exc) from exc
    except GateFailure as failure:
        typer.echo(failure.report.render(), err=True)
        typer.echo("0 sent", err=True)
        raise typer.Exit(2) from failure
    typer.echo(
        f"run {result.run_id}: {result.packs} packs, sent {result.sent}, "
        f"already sent {result.skipped}, reconciled {result.reconciled}"
    )
    for email in result.drifted:
        typer.echo(f"warning: {email} was sent an earlier version of its pack", err=True)


@app.command()
def verify(
    week: Week,
    roster: Roster,
    facts: Facts,
    template: Template,
    stores: StoresOpt = None,
    workdir: Workdir = Path("burstgate-work"),
    run_id: RunIdOpt = None,
) -> None:
    """Render every pack and run the gate, without sending anything."""
    cfg = _config(week, roster, facts, stores, template, workdir, run_id)
    try:
        _run_id, _inputs, packs, report = prepare(cfg)
    except DataError as exc:
        raise _data_error(exc) from exc
    typer.echo(report.render())
    typer.echo(f"{len(packs)} packs rendered, 0 sent")
    if not report.ok:
        raise typer.Exit(2)


@app.command()
def status(
    run_id: Annotated[str, typer.Argument(help="Run id printed by `run`.")],
    workdir: Workdir = Path("burstgate-work"),
) -> None:
    """Show how far a run got, from the ledger."""
    path = workdir / "ledger.sqlite"
    if not path.exists():
        typer.echo(f"error: no ledger at {path}", err=True)
        raise typer.Exit(1)
    with Ledger(path) as ledger:
        rows = ledger.rows(run_id)
        if not rows:
            typer.echo(f"error: no deliveries recorded for run {run_id}", err=True)
            raise typer.Exit(1)
        counts = ledger.counts(run_id)
    typer.echo(f"run {run_id}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    for row in rows:
        if row.state != "sent":
            typer.echo(f"  {row.state:<9} {row.recipient}")


@app.command()
def demo(
    workdir: Annotated[Path, typer.Option("--workdir", help="Scratch directory.")] = Path(
        "burstgate-demo"
    ),
) -> None:
    """Run the planted scenarios on the seeded 120-store chain."""
    from .demo import run_demo

    raise typer.Exit(run_demo(workdir, typer.echo))


def _print_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_print_version, is_eager=True, help="Show version."),
    ] = False,
) -> None:
    """Burst weekly store P&L packs, gated by a re-read of every rendered file."""
