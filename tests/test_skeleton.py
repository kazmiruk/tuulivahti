"""Skeleton tests for M0 task 1.1: the package imports and the `vahti` entry point works.

Reference: openspec/changes/m0-markets-core/tasks.md (1.1).
"""

from __future__ import annotations

from typer.testing import CliRunner

from tuulivahti import __version__
from tuulivahti.cli import app

runner = CliRunner()


def test_skeleton__version_flag():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"vahti {__version__}"


def test_skeleton__help_lists_program():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Tuulivahti" in result.stdout
