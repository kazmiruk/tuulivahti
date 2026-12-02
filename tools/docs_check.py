#!/usr/bin/env python3
"""Documentation checks: explainers present, complete and in sync with the repository.

Purpose: enforce the `project-documentation` spec so every change stays understandable
without reading code.
Inputs: the repository (`openspec/changes/*/explainer.md`, `openspec/changes/archive/`,
`docs/explainers/`, `src/tuulivahti/**/*.py`).
Outputs: findings printed one per line (`ERROR` or `WARNING`); exit code 1 if any error.

Rules implemented here:
  - headings: every active change's explainer has the ten required headings (error);
  - worked example: "How it works" has an example with numbers (warning; heuristic: at least
    five numbers, or the word "example" with at least three, after list markers and V-ids
    are removed);
  - results: with `--pre-archive <change>`, "Results" is not the placeholder (error);
  - index: `docs/explainers/README.md` lists every active change (error);
  - published: every archived change has `docs/explainers/<NN>-<name>.md`, listed in the
    index (error);
  - module docstrings: every module under `src/tuulivahti` starts with a docstring that links
    to `docs/`, `openspec/` or an explainer (error);
  - explainer sync (pull requests only, `--base <ref>`): a change to engine defaults, formulas
    or thresholds also touches an explainer or `docs/engine.md` / `docs/benchmark.md`, unless the
    PR has the label `no-explainer-change` and a one-line reason in the section "Explainer
    exemption" of its description (error otherwise; the reason is printed to the log).
  - images: every `![alt](path)` points to an existing file under `docs/images/` (error);
    every SVG in `docs/images/` is written by `docs/images/src/make_figures.py` (error);
    every embedded figure is followed by a line that starts with an italic caption (warning).
Run: `python tools/docs_check.py`.
Explained in: docs/explainers/README.md and
openspec/changes/m0-markets-core/specs/project-documentation/spec.md.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REQUIRED_HEADINGS = [
    "Summary",
    "The problem",
    "Key concepts",
    "How it works",
    "Decisions and why",
    "How we know it works",
    "Limits and risks",
    "What it enables next",
    "Results",
    "Glossary",
]
RESULTS_PLACEHOLDER = "To be filled after implementation"
_ARCHIVE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")

IMAGE_REF = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "spikes", "data", "cache", "reports"}
FIGURE_GENERATOR = Path("docs") / "images" / "src" / "make_figures.py"

# Files whose defaults, formulas or thresholds must stay explained (AGENTS.md, "Hard rules").
GUARDED_PATHS = (
    "config/engine.yaml",
    "src/tuulivahti/engine/",
    "config/settle.yaml",
    "src/tuulivahti/defaults/settle.yaml",
    "src/tuulivahti/settle.py",
    "src/tuulivahti/benchmark.py",
)
REFERENCE_DOCS = ("docs/engine.md", "docs/benchmark.md")
EXEMPTION_LABEL = "no-explainer-change"


@dataclass(frozen=True)
class Finding:
    level: str  # "error" or "warning"
    rule: str
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.level.upper():7} [{self.rule}] {self.where}: {self.message}"


def split_sections(text: str) -> dict[str, str]:
    """Map each `## Heading` (outside code fences) to its body text."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            current = match.group(1)
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def active_changes(root: Path) -> list[Path]:
    base = root / "openspec" / "changes"
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and p.name != "archive")


def _read_explainer(change: Path) -> tuple[str | None, Finding | None]:
    path = change / "explainer.md"
    if not path.is_file():
        return None, Finding("error", "explainer", change.name, "explainer.md is missing")
    return path.read_text(encoding="utf-8"), None


def check_headings(change: Path) -> list[Finding]:
    text, missing = _read_explainer(change)
    if text is None:
        return [missing] if missing else []
    present = split_sections(text)
    return [
        Finding("error", "headings", change.name, f"explainer lacks the heading '{heading}'")
        for heading in REQUIRED_HEADINGS
        if heading not in present
    ]


def _numbers_in(section: str) -> int:
    body = re.sub(r"```.*?```", "", section, flags=re.S)
    body = re.sub(r"(?m)^\s*\d+[.)]\s+", "", body)  # list indices
    body = re.sub(r"\bV\d+[a-e]?\b", "", body)  # verification item ids
    return len(re.findall(r"\b\d+(?:[.,]\d+)?\b", body))


def check_worked_example(change: Path) -> list[Finding]:
    text, _ = _read_explainer(change)
    if text is None:
        return []
    section = split_sections(text).get("How it works", "")
    numbers = _numbers_in(section)
    if numbers >= 5 or ("example" in section.lower() and numbers >= 3):
        return []
    return [
        Finding(
            "warning",
            "worked-example",
            change.name,
            "'How it works' has no worked example with numbers",
        )
    ]


def check_results_filled(change: Path) -> list[Finding]:
    text, missing = _read_explainer(change)
    if text is None:
        return [missing] if missing else []
    results = split_sections(text).get("Results", "")
    if not results or RESULTS_PLACEHOLDER.lower() in results.lower():
        return [
            Finding(
                "error",
                "results",
                change.name,
                "Results still says it is to be filled; add measured results before archive",
            )
        ]
    return []


def check_index_lists_changes(root: Path) -> list[Finding]:
    index_path = root / "docs" / "explainers" / "README.md"
    changes = active_changes(root)
    if not changes:
        return []
    if not index_path.is_file():
        return [Finding("error", "index", "docs/explainers/README.md", "index file is missing")]
    index = index_path.read_text(encoding="utf-8")
    return [
        Finding("error", "index", change.name, "not listed in docs/explainers/README.md")
        for change in changes
        if change.name not in index
    ]


def check_published_explainers(root: Path) -> list[Finding]:
    archive = root / "openspec" / "changes" / "archive"
    if not archive.is_dir():
        return []
    published = root / "docs" / "explainers"
    index = (published / "README.md").read_text(encoding="utf-8") if published.is_dir() else ""
    findings = []
    for entry in sorted(p for p in archive.iterdir() if p.is_dir()):
        name = _ARCHIVE_PREFIX.sub("", entry.name)
        matches = list(published.glob(f"[0-9][0-9]-{name}.md")) if published.is_dir() else []
        if not matches:
            findings.append(
                Finding(
                    "error",
                    "published",
                    name,
                    "archived change has no docs/explainers/<NN>-<name>.md",
                )
            )
        elif name not in index:
            findings.append(
                Finding("error", "published", name, "docs/explainers/README.md does not list it")
            )
    return findings


def check_module_docstrings(root: Path) -> list[Finding]:
    package = root / "src" / "tuulivahti"
    findings = []
    for path in sorted(package.rglob("*.py")):
        if path.name.startswith("_") and path.name != "__init__.py":
            continue
        relative = path.relative_to(root).as_posix()
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
        if not docstring:
            findings.append(Finding("error", "docstring", relative, "module has no docstring"))
        elif not re.search(r"docs/|openspec/|explainer", docstring):
            findings.append(
                Finding(
                    "error",
                    "docstring",
                    relative,
                    "module docstring has no link to docs/ or an explainer",
                )
            )
    return findings


def markdown_files(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*.md") if not _SKIP_DIRS.intersection(p.relative_to(root).parts[:-1])
    )


def _resolve_image(root: Path, markdown: Path, ref: str) -> Path:
    base = root if ref.startswith("/") else markdown.parent
    return (base / ref.lstrip("/")).resolve()


def check_images(root: Path) -> list[Finding]:
    """Image references exist under docs/images/; SVGs have a generator; figures have captions."""
    findings: list[Finding] = []
    images_dir = (root / "docs" / "images").resolve()
    for markdown in markdown_files(root):
        relative = markdown.relative_to(root).as_posix()
        lines = markdown.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            for match in IMAGE_REF.finditer(line):
                ref = match.group(1)
                if re.match(r"[a-z]+://", ref) or "<" in ref:  # URLs and template placeholders
                    continue
                target = _resolve_image(root, markdown, ref)
                where = f"{relative}:{number}"
                if not target.is_file():
                    findings.append(Finding("error", "image", where, f"image {ref} does not exist"))
                elif images_dir not in target.parents:
                    findings.append(
                        Finding("error", "image", where, f"image {ref} must live in docs/images/")
                    )
                following = next((x.strip() for x in lines[number:] if x.strip()), "")
                if not re.match(r"^\*[^*\s].*?\*", following):  # an italic span opens the line
                    findings.append(
                        Finding("warning", "caption", where, f"image {ref} has no italic caption")
                    )
    generator = root / FIGURE_GENERATOR
    written = (
        set(re.findall(r"""save\(\s*\w+\s*,\s*["']([^"']+)["']""", generator.read_text("utf-8")))
        if generator.is_file()
        else set()
    )
    if images_dir.is_dir():
        for svg in sorted(images_dir.glob("*.svg")):
            if svg.stem not in written:
                findings.append(
                    Finding(
                        "error",
                        "image",
                        f"docs/images/{svg.name}",
                        f"no function in {FIGURE_GENERATOR.as_posix()} writes it",
                    )
                )
    return findings


def _is_guarded(path: str) -> bool:
    return any(path == g or (g.endswith("/") and path.startswith(g)) for g in GUARDED_PATHS)


def _is_explanation(path: str) -> bool:
    return (
        path in REFERENCE_DOCS
        or path.startswith("docs/explainers/")
        or re.fullmatch(r"openspec/changes/.+/explainer\.md", path) is not None
    )


def exemption_reason(pr_body: str) -> str:
    """First non-empty line under the heading 'Explainer exemption' (HTML comments ignored)."""
    body = re.sub(r"<!--.*?-->", "", pr_body or "", flags=re.S)
    match = re.search(r"(?im)^#+\s*Explainer exemption\s*$(.*?)(?=^#|\Z)", body, flags=re.S)
    if not match:
        return ""
    lines = [line.strip() for line in match.group(1).splitlines() if line.strip()]
    return lines[0] if lines else ""


def check_explainer_sync(
    changed_files: list[str], labels: list[str], pr_body: str = ""
) -> list[Finding]:
    guarded = [f for f in changed_files if _is_guarded(f)]
    if not guarded or any(_is_explanation(f) for f in changed_files):
        return []
    where = ", ".join(guarded)
    if EXEMPTION_LABEL in labels:
        reason = exemption_reason(pr_body)
        if reason:
            return [
                Finding("info", "explainer-sync", where, f"exempt ({EXEMPTION_LABEL}): {reason}")
            ]
        return [
            Finding(
                "error",
                "explainer-sync",
                where,
                f"label {EXEMPTION_LABEL} needs a one-line reason under 'Explainer exemption' "
                "in the pull request description",
            )
        ]
    return [
        Finding(
            "error",
            "explainer-sync",
            where,
            "defaults, formulas or thresholds changed but no explainer or docs/engine.md / "
            "docs/benchmark.md was updated; update the explanation or label the PR "
            f"{EXEMPTION_LABEL}",
        )
    ]


def changed_files(root: Path, base: str) -> list[str]:
    """Files changed on this branch relative to `base` (merge-base diff)."""
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


def run_checks(root: Path, pre_archive: str | None = None) -> list[Finding]:
    findings: list[Finding] = []
    changes = active_changes(root)
    for change in changes:
        findings += check_headings(change)
        findings += check_worked_example(change)
    if pre_archive:
        target = root / "openspec" / "changes" / pre_archive
        if not target.is_dir():
            findings.append(Finding("error", "results", pre_archive, "no such active change"))
        else:
            findings += check_results_filled(target)
    findings += check_images(root)
    findings += check_index_lists_changes(root)
    findings += check_published_explainers(root)
    if (root / "src" / "tuulivahti").is_dir():
        findings += check_module_docstrings(root)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that documentation is complete.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--pre-archive", metavar="CHANGE", help="also require filled Results")
    parser.add_argument("--base", metavar="REF", help="pull request base ref: enable the sync rule")
    parser.add_argument("--labels", default="", help="comma-separated pull request labels")
    parser.add_argument("--pr-body", default="", help="pull request description text")
    args = parser.parse_args(argv)
    findings = run_checks(args.root, args.pre_archive)
    if args.base:
        labels = [x.strip() for x in args.labels.split(",") if x.strip()]
        files = changed_files(args.root, args.base)
        findings += check_explainer_sync(files, labels, args.pr_body)
    for finding in findings:
        print(finding)
    errors = sum(1 for f in findings if f.level == "error")
    warnings = sum(1 for f in findings if f.level == "warning")
    print(f"docs check: {errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
