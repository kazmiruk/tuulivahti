"""Command-line entry point `vahti`.

Purpose: one place that wires the subcommands (`init`, `backfill`, `update`, `quality`,
`attribution`, `settle`, `report`) as they are implemented milestone by milestone.
Inputs: command-line arguments; credentials from the environment or `.env`.
Outputs: exit code and console output; subcommands write to the data store and `reports/`.
Explained in: docs/architecture.md (CLI) and openspec/changes/m0-markets-core/tasks.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from tuulivahti import __version__
from tuulivahti.data.project import init_project

app = typer.Typer(
    name="vahti",
    help="Tuulivahti: wind nowcasting and imbalance early warning for Finland.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"vahti {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Tuulivahti command-line interface."""


@app.command()
def init(
    path: Annotated[
        Path,
        typer.Option(
            "--path",
            help="Project root in which to create config/, data/, cache/, reports/, .env.example.",
        ),
    ] = Path("."),
) -> None:
    """Create the directory layout and `.env.example`; existing files are never overwritten."""
    result = init_project(path)
    for item in result.created:
        typer.echo(f"created   {item}")
    for item in result.existing:
        typer.echo(f"exists    {item}")
    if any(p.name == ".env.example" for p in result.created):
        typer.echo("Next: cp .env.example .env and fill in your keys (never commit .env).")
