"""Tests for the dependency-policy requirement enforced by tools/licence_check.py (M0 task 1c.1).

Fixture environments are directories with ``*.dist-info/METADATA`` files, so no real package is
installed. Reference: openspec/changes/m0-markets-core/specs/dependency-policy/spec.md and
docs/dependencies.md.
"""

from __future__ import annotations

from pathlib import Path

import licence_check
import pytest

POLICY = """# Dependency policy

## Reviewed exceptions

| Package | Licence | Why allowed | Approved by / date |
|---|---|---|---|
| odd-lib (dev only) | Custom-permissive | reviewed, permissive | Alice, 2026-12-01 |
| waiting-lib | Custom | proposed | **pending human approval** |
"""


def add_package(site: Path, name: str, *, expression=None, classifiers=(), text=None) -> None:
    dist = site / f"{name.replace('-', '_')}-1.0.dist-info"
    dist.mkdir(parents=True)
    lines = ["Metadata-Version: 2.4", f"Name: {name}", "Version: 1.0"]
    if expression:
        lines.append(f"License-Expression: {expression}")
    if text:
        lines.append(f"License: {text}")
    lines += [f"Classifier: License :: {c}" for c in classifiers]
    (dist / "METADATA").write_text("\n".join(lines) + "\n")


def run(site: Path, tmp_path: Path, capsys, policy: str = POLICY) -> tuple[int, str]:
    policy_file = tmp_path / "dependencies.md"
    policy_file.write_text(policy)
    code = licence_check.main(["--path", str(site), "--policy", str(policy_file)])
    return code, capsys.readouterr().out


@pytest.mark.parametrize(
    "expression, rank",
    [
        ("MIT", licence_check.ALLOWED),
        ("BSD-3-Clause AND 0BSD AND Zlib", licence_check.ALLOWED),
        ("Apache-2.0 OR GPL-3.0-only", licence_check.ALLOWED),  # best alternative wins
        ("MIT AND GPL-3.0-or-later", licence_check.DENIED),  # worst component wins
        ("(MIT OR BSD-2-Clause) AND ISC", licence_check.ALLOWED),
        ("MPL-2.0", licence_check.CARE),
        ("LGPL-3.0-or-later", licence_check.APPROVAL),
        ("AGPL-3.0-only", licence_check.DENIED),
        ("GPL-2.0-only WITH Classpath-exception-2.0", licence_check.DENIED),
        ("PolyForm-Noncommercial-1.0.0", licence_check.DENIED),
        ("CC-BY-NC-4.0", licence_check.DENIED),
        ("Something-Custom", licence_check.UNKNOWN),
        ("MIT AND", licence_check.UNKNOWN),  # malformed: fail closed,
    ],
)
def test_dependency_policy__expression_classification(expression, rank):
    assert licence_check.classify_expression(expression) == rank


def test_dependency_policy__gpl_package_fails_the_check(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "good-lib", expression="MIT")
    add_package(site, "satpy-like", expression="GPL-3.0-or-later")
    code, out = run(site, tmp_path, capsys)
    assert code == 1
    assert "satpy-like" in out and "not allowed" in out and "good-lib" not in out


def test_dependency_policy__permissive_environment_passes(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "a", expression="BSD-3-Clause")
    add_package(site, "b", classifiers=["OSI Approved :: MIT License"])
    add_package(site, "c", classifiers=["OSI Approved :: Python Software Foundation License"])
    add_package(site, "d", text="Apache License, Version 2.0 ...")
    add_package(site, "certifi-like", expression="MPL-2.0")
    code, out = run(site, tmp_path, capsys)
    assert code == 0 and "0 problem(s)" in out


@pytest.mark.parametrize(
    "kwargs",
    [
        {"classifiers": ["OSI Approved :: GNU General Public License v3 (GPLv3)"]},
        {
            "classifiers": [
                "OSI Approved :: MIT License",
                "OSI Approved :: GNU Affero General Public License v3",
            ]
        },
        {"text": "GNU General Public License version 2 or later"},
        {"text": "Free for non-commercial and academic use only"},
    ],
)
def test_dependency_policy__legacy_metadata_forms_are_checked_too(tmp_path, capsys, kwargs):
    site = tmp_path / "site"
    add_package(site, "legacy", **kwargs)
    code, out = run(site, tmp_path, capsys)
    assert code == 1 and "legacy" in out


def test_dependency_policy__unknown_licence_fails_until_in_exceptions_table(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "mystery", expression="Custom-1.0")
    code, out = run(site, tmp_path, capsys)
    assert code == 1 and "unknown licence" in out and "add a reviewed row" in out
    code, out = run(site, tmp_path, capsys, POLICY.replace("odd-lib", "mystery"))
    assert code == 0


def test_dependency_policy__pending_exception_does_not_pass(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "waiting_lib", expression="Custom-1.0")
    code, out = run(site, tmp_path, capsys)
    assert code == 1 and "still pending" in out


def test_dependency_policy__lgpl_needs_a_recorded_approval(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "pyresample-like", expression="LGPL-3.0-or-later")
    assert run(site, tmp_path, capsys)[0] == 1
    approved = POLICY.replace("odd-lib", "pyresample-like")
    assert run(site, tmp_path, capsys, approved)[0] == 0


def test_dependency_policy__exceptions_cannot_override_denied(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "odd-lib", expression="GPL-3.0-only")
    code, out = run(site, tmp_path, capsys)
    assert code == 1 and "cannot override" in out


def test_dependency_policy__package_without_any_licence_metadata_is_unknown(tmp_path, capsys):
    site = tmp_path / "site"
    add_package(site, "silent")
    code, out = run(site, tmp_path, capsys)
    assert code == 1 and "(none declared)" in out


def test_dependency_policy__exceptions_table_parsing():
    parsed = licence_check.read_exceptions(Path("/nonexistent"))
    assert parsed.approved == frozenset() and parsed.pending == frozenset()


def test_dependency_policy__project_policy_file_has_a_parsable_exceptions_table():
    root = Path(__file__).resolve().parent.parent
    parsed = licence_check.read_exceptions(root / "docs" / "dependencies.md")
    assert "pillow" in parsed.approved | parsed.pending
