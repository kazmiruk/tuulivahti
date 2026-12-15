"""Tests for M0 task 1.2: `vahti init` creates the project layout safely.

Reference: openspec/changes/m0-markets-core/tasks.md (1.2) and docs/architecture.md (Storage).
"""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from typer.testing import CliRunner

from tuulivahti.cli import app
from tuulivahti.config import resolve_paths
from tuulivahti.data.project import DEFAULT_FILES, init_project

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parent.parent


def test_init__creates_layout(tmp_path):
    result = init_project(tmp_path)
    for name in ("config", "data", "cache", "reports"):
        assert (tmp_path / name).is_dir()
    assert (tmp_path / ".env.example").is_file()
    assert (tmp_path / "config" / "catalog.yaml").is_file()
    assert len(result.created) == 4 + len(DEFAULT_FILES)
    assert result.existing == []


def test_init__is_idempotent_and_never_overwrites(tmp_path):
    (tmp_path / ".env.example").write_text("MY_OWN=1\n")
    first = init_project(tmp_path)
    second = init_project(tmp_path)
    assert (tmp_path / ".env.example").read_text() == "MY_OWN=1\n"
    assert second.created == []
    assert len(second.existing) == 4 + len(DEFAULT_FILES)
    assert (tmp_path / ".env.example") in first.existing


def test_init__honours_data_and_cache_dir_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.delenv("VAHTI_DATA_DIR", raising=False)
    monkeypatch.delenv("VAHTI_CACHE_DIR", raising=False)
    absolute_cache = tmp_path / "elsewhere" / "cache"
    (tmp_path / ".env").write_text(f"VAHTI_DATA_DIR=./store\nVAHTI_CACHE_DIR={absolute_cache}\n")
    paths = resolve_paths(tmp_path)
    assert paths.data_dir == (tmp_path / "store").resolve()
    assert paths.cache_dir == absolute_cache


def test_init__environment_wins_over_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("VAHTI_DATA_DIR=from_dotenv\n")
    monkeypatch.setenv("VAHTI_DATA_DIR", "from_env")
    assert resolve_paths(tmp_path).data_dir == (tmp_path / "from_env").resolve()


def test_init__defaults_when_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("VAHTI_DATA_DIR", raising=False)
    monkeypatch.delenv("VAHTI_CACHE_DIR", raising=False)
    paths = resolve_paths(tmp_path)
    assert paths.data_dir == (tmp_path / "data").resolve()
    assert paths.cache_dir == (tmp_path / "cache").resolve()


def test_init__cli_reports_created_files(tmp_path):
    result = runner.invoke(app, ["init", "--path", str(tmp_path)])
    assert result.exit_code == 0
    assert "created" in result.stdout
    assert "cp .env.example .env" in result.stdout


def test_init__packaged_env_example_matches_repo_template():
    packaged = (files("tuulivahti") / "defaults" / "env.example").read_text(encoding="utf-8")
    assert packaged == (REPO_ROOT / ".env.example").read_text(encoding="utf-8")


def test_init__env_example_has_no_secret_values():
    secrets = ("KEY", "TOKEN", "SECRET", "PASSWORD", "USERNAME")
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name.endswith(secrets):
            assert value.strip() == "", f"{name} must be empty in the template"
