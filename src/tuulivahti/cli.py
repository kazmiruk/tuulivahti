"""Command-line entry point `vahti`.

Purpose: one place that wires the subcommands (`init`, `backfill`, `update`, `quality`,
`attribution`, `settle`, `report`) as they are implemented milestone by milestone.
Inputs: command-line arguments; credentials from the environment or `.env`.
Outputs: exit code and console output; subcommands write to the data store and `reports/`.
Explained in: docs/architecture.md (CLI) and openspec/changes/m0-markets-core/tasks.md.
"""

from __future__ import annotations

import typer

from tuulivahti import __version__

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
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    """Tuulivahti command-line interface."""
