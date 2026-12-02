"""Tests for the project-documentation requirements enforced by tools/docs_check.py (M0 task 1b.1).

Each rule is exercised on a small fixture repository so that failing and passing cases are both
covered. Reference: openspec/changes/m0-markets-core/specs/project-documentation/spec.md.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import docs_check
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

HEADINGS = docs_check.REQUIRED_HEADINGS
NUMERIC_HOW = (
    "Worked example: forecast 1 000 MW, actual 900 MW, so the error is 100 MW (10 %) "
    "and costs 2 250 EUR at 150 EUR/MWh."
)


def explainer_text(
    *, skip: str | None = None, how: str = NUMERIC_HOW, results: str = "Done: 3."
) -> str:
    parts = ["# Explainer: fixture\n"]
    for heading in HEADINGS:
        if heading == skip:
            continue
        body = {"How it works": how, "Results": results}.get(heading, "text")
        parts.append(f"## {heading}\n\n{body}\n")
    return "\n".join(parts)


def make_repo(
    tmp_path: Path, text: str | None = None, name: str = "m9-fixture", indexed: bool = True
) -> Path:
    change = tmp_path / "openspec" / "changes" / name
    change.mkdir(parents=True)
    (change / "explainer.md").write_text(text if text is not None else explainer_text())
    if indexed:
        (tmp_path / "docs" / "explainers").mkdir(parents=True)
        (tmp_path / "docs" / "explainers" / "README.md").write_text(f"| 09 | {name} |\n")
    return tmp_path


def rules(findings, level: str | None = None) -> list[str]:
    return [f.rule for f in findings if level is None or f.level == level]


def test_project_documentation__complete_explainer_passes(tmp_path):
    assert docs_check.run_checks(make_repo(tmp_path)) == []


def test_project_documentation__index_must_list_every_change(tmp_path):
    root = make_repo(tmp_path, indexed=False)
    assert "index file is missing" in str(docs_check.run_checks(root)[0])
    (root / "docs" / "explainers").mkdir(parents=True)
    (root / "docs" / "explainers" / "README.md").write_text("| 01 | other-change |\n")
    findings = docs_check.run_checks(root)
    assert rules(findings, "error") == ["index"]
    assert "m9-fixture" in str(findings[0])


def test_project_documentation__repository_index_lists_all_six_planned_changes():
    index = (REPO_ROOT / "docs" / "explainers" / "README.md").read_text()
    planned = [
        "m0-markets-core",
        "m1-weather-and-fleet",
        "m2-satellite-inputs",
        "m3-analysis-cycle",
        "m4-nowcast-models",
        "m5-fingrid-benchmark",
    ]
    assert all(name in index for name in planned)


def test_project_documentation__heading_missing(tmp_path):
    root = make_repo(tmp_path, explainer_text(skip="How we know it works"))
    findings = docs_check.run_checks(root)
    assert rules(findings, "error") == ["headings"]
    assert "m9-fixture" in str(findings[0]) and "How we know it works" in str(findings[0])


def test_project_documentation__explainer_file_missing(tmp_path):
    (tmp_path / "openspec" / "changes" / "m9-fixture").mkdir(parents=True)
    findings = docs_check.run_checks(tmp_path)
    assert "explainer.md is missing" in str(findings[0])


def test_project_documentation__worked_example_warning(tmp_path):
    root = make_repo(tmp_path, explainer_text(how="Data flows from the source into the store."))
    findings = docs_check.run_checks(root)
    assert rules(findings) == ["worked-example"]
    assert findings[0].level == "warning"


def test_project_documentation__numbers_in_list_indices_do_not_count(tmp_path):
    how = "1. First step.\n2. Second step.\n3. Third step.\n4. Fourth step.\n5. Fifth step (V2)."
    findings = docs_check.run_checks(make_repo(tmp_path, explainer_text(how=how)))
    assert rules(findings) == ["worked-example"]


def test_project_documentation__placeholder_left_fails_pre_archive(tmp_path):
    placeholder = f"{docs_check.RESULTS_PLACEHOLDER}."
    root = make_repo(tmp_path, explainer_text(results=placeholder))
    assert docs_check.run_checks(root) == []  # normal mode: placeholder is fine while in progress
    findings = docs_check.run_checks(root, pre_archive="m9-fixture")
    assert rules(findings, "error") == ["results"]


def test_project_documentation__filled_results_pass_pre_archive(tmp_path):
    root = make_repo(tmp_path)
    assert docs_check.run_checks(root, pre_archive="m9-fixture") == []


def test_project_documentation__pre_archive_unknown_change(tmp_path):
    findings = docs_check.run_checks(make_repo(tmp_path), pre_archive="nope")
    assert "no such active change" in str(findings[0])


def test_project_documentation__archived_change_without_published_explainer(tmp_path):
    (tmp_path / "openspec" / "changes" / "archive" / "2026-12-31-m9-fixture").mkdir(parents=True)
    findings = docs_check.run_checks(tmp_path)
    assert rules(findings, "error") == ["published"]
    assert "m9-fixture" in str(findings[0])


def test_project_documentation__published_explainer_must_be_indexed(tmp_path):
    (tmp_path / "openspec" / "changes" / "archive" / "2026-12-31-m9-fixture").mkdir(parents=True)
    published = tmp_path / "docs" / "explainers"
    published.mkdir(parents=True)
    (published / "09-m9-fixture.md").write_text("# done\n")
    (published / "README.md").write_text("| 09 | other |\n")
    assert "does not list it" in str(docs_check.run_checks(tmp_path)[0])
    (published / "README.md").write_text("| 09 | m9-fixture |\n")
    assert docs_check.run_checks(tmp_path) == []


def write_module(root: Path, name: str, source: str) -> None:
    package = root / "src" / "tuulivahti"
    package.mkdir(parents=True, exist_ok=True)
    (package / name).write_text(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('"""Purpose. Explained in: docs/engine.md."""\n', []),
        ('"""Purpose. See the explainer."""\n', []),
        ('"""Purpose only, no pointer to the docs."""\n', ["docstring"]),
        ("x = 1\n", ["docstring"]),
    ],
)
def test_project_documentation__module_docstring_needs_link(tmp_path, source, expected):
    write_module(tmp_path, "mod.py", source)
    assert rules(docs_check.run_checks(tmp_path)) == expected


def test_project_documentation__private_modules_are_skipped(tmp_path):
    write_module(tmp_path, "_helper.py", "x = 1\n")
    assert docs_check.run_checks(tmp_path) == []


def add_figure(root: Path, name: str = "fig", *, generated: bool = True, svg: bool = True) -> None:
    images = root / "docs" / "images"
    (images / "src").mkdir(parents=True, exist_ok=True)
    if svg:
        (images / f"{name}.svg").write_text("<svg/>")
    body = f'save(fig, "{name}")\n' if generated else "pass\n"
    (images / "src" / "make_figures.py").write_text(body)


def with_explainer_body(root: Path, extra: str) -> None:
    path = root / "openspec" / "changes" / "m9-fixture" / "explainer.md"
    path.write_text(path.read_text() + "\n" + extra)


def test_project_documentation__missing_image_is_reported_with_file_and_reference(tmp_path):
    root = make_repo(tmp_path)
    with_explainer_body(root, "![Gone](/docs/images/gone.svg)\n\n*Caption.*\n")
    errors = [f for f in docs_check.run_checks(root) if f.level == "error"]
    assert len(errors) == 1
    assert "explainer.md" in errors[0].where and "gone.svg" in errors[0].message


def test_project_documentation__existing_generated_image_with_caption_passes(tmp_path):
    root = make_repo(tmp_path)
    add_figure(root)
    with_explainer_body(root, "![Fig](/docs/images/fig.svg)\n\n*Caption.* More text.\n")
    assert docs_check.run_checks(root) == []


def test_project_documentation__relative_image_path_resolves_from_the_document(tmp_path):
    root = make_repo(tmp_path)
    add_figure(root)
    (root / "docs" / "engine.md").write_text("![Fig](images/fig.svg)\n\n*Caption.*\n")
    assert docs_check.run_checks(root) == []


def test_project_documentation__svg_without_generator_function_fails(tmp_path):
    root = make_repo(tmp_path)
    add_figure(root, generated=False)
    errors = [f for f in docs_check.run_checks(root) if f.level == "error"]
    assert [f.where for f in errors] == ["docs/images/fig.svg"]


def test_project_documentation__image_outside_docs_images_fails(tmp_path):
    root = make_repo(tmp_path)
    (root / "shot.png").write_bytes(b"png")
    with_explainer_body(root, "![Shot](/shot.png)\n\n*Caption.*\n")
    assert "must live in docs/images" in str(docs_check.run_checks(root)[0])


def test_project_documentation__figure_without_caption_warns(tmp_path):
    root = make_repo(tmp_path)
    add_figure(root)
    with_explainer_body(root, "![Fig](/docs/images/fig.svg)\n\nPlain text, no caption.\n")
    findings = docs_check.run_checks(root)
    assert rules(findings, "error") == [] and rules(findings, "warning") == ["caption"]


def test_project_documentation__template_placeholders_and_urls_are_ignored(tmp_path):
    root = make_repo(tmp_path)
    with_explainer_body(
        root, "![T](/docs/images/<name>.svg)\n\n*C.*\n\n![U](https://example.org/a.png)\n\n*C.*\n"
    )
    assert docs_check.run_checks(root) == []


def test_project_documentation__repository_passes_its_own_check():
    errors = [f for f in docs_check.run_checks(REPO_ROOT) if f.level == "error"]
    assert errors == [], "\n".join(map(str, errors))


def test_project_documentation__cli_exit_codes(tmp_path, capsys):
    assert docs_check.main(["--root", str(make_repo(tmp_path))]) == 0
    broken = make_repo(tmp_path / "b", explainer_text(skip="Glossary"))
    assert docs_check.main(["--root", str(broken)]) == 1
    assert "Glossary" in capsys.readouterr().out


# ---- explainer sync (pull requests) ----------------------------------------------------------


def test_project_documentation__silent_threshold_change():
    findings = docs_check.check_explainer_sync(["config/engine.yaml"], labels=[])
    assert [f.level for f in findings] == ["error"]
    assert "update the explanation" in findings[0].message
    assert "config/engine.yaml" in findings[0].where


@pytest.mark.parametrize(
    "guarded",
    [
        "config/engine.yaml",
        "src/tuulivahti/engine/analysis.py",
        "src/tuulivahti/settle.py",
        "src/tuulivahti/benchmark.py",
    ],
)
@pytest.mark.parametrize(
    "explanation",
    [
        "docs/engine.md",
        "docs/benchmark.md",
        "openspec/changes/m3-analysis-cycle/explainer.md",
        "docs/explainers/03-m3-analysis-cycle.md",
    ],
)
def test_project_documentation__touching_an_explanation_satisfies_the_rule(guarded, explanation):
    assert docs_check.check_explainer_sync([guarded, explanation], labels=[]) == []


def test_project_documentation__unguarded_changes_need_no_explanation():
    files = ["src/tuulivahti/cli.py", "README.md", "tests/test_x.py"]
    assert docs_check.check_explainer_sync(files, labels=[]) == []


def test_project_documentation__explicit_exemption():
    body = (
        "## What\nx\n\n## Explainer exemption\n\n<!-- hint -->\nRename only, no behaviour change.\n"
    )
    findings = docs_check.check_explainer_sync(
        ["src/tuulivahti/settle.py"], labels=["no-explainer-change"], pr_body=body
    )
    assert [f.level for f in findings] == ["info"]
    assert "Rename only, no behaviour change." in findings[0].message


def test_project_documentation__exemption_label_without_reason_fails():
    body = "## Explainer exemption\n\n<!-- only the template hint -->\n"
    findings = docs_check.check_explainer_sync(
        ["src/tuulivahti/settle.py"], labels=["no-explainer-change"], pr_body=body
    )
    assert [f.level for f in findings] == ["error"]
    assert "one-line reason" in findings[0].message


def test_project_documentation__reason_without_label_does_not_exempt():
    body = "## Explainer exemption\nJust a refactor.\n"
    findings = docs_check.check_explainer_sync(["config/engine.yaml"], labels=[], pr_body=body)
    assert [f.level for f in findings] == ["error"]


def test_project_documentation__sync_rule_on_a_real_git_branch(tmp_path, capsys):
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "engine.yaml").write_text("tau_min: 90\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "feature")
    (tmp_path / "config" / "engine.yaml").write_text("tau_min: 60\n")
    git("commit", "-qam", "change tau")

    assert docs_check.main(["--root", str(tmp_path), "--base", "main"]) == 1
    assert "explainer-sync" in capsys.readouterr().out

    exempt = ["--labels", "no-explainer-change", "--pr-body", "## Explainer exemption\nTypo fix."]
    assert docs_check.main(["--root", str(tmp_path), "--base", "main", *exempt]) == 0
    assert "Typo fix." in capsys.readouterr().out

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "engine.md").write_text("tau is 60 min\n")
    git("add", "-A")
    git("commit", "-q", "-m", "explain")
    assert docs_check.main(["--root", str(tmp_path), "--base", "main"]) == 0


def test_project_documentation__settlement_defaults_are_guarded():
    for path in ("config/settle.yaml", "src/tuulivahti/defaults/settle.yaml"):
        findings = docs_check.check_explainer_sync([path], labels=[])
        assert len(findings) == 1 and path in findings[0].where
    assert (
        docs_check.check_explainer_sync(["config/settle.yaml", "docs/benchmark.md"], labels=[])
        == []
    )
