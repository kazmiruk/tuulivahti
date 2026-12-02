"""Dependency licence check against the policy in docs/dependencies.md (M0 task 1c.1).

Inputs: the licence metadata of every installed distribution (``License-Expression``, trove
classifiers, free-text ``License`` field) and the "Reviewed exceptions" table of
``docs/dependencies.md``.
Outputs: one line per problem and exit code 1 when any installed package is denied, unknown,
needs human approval without a recorded approval, or has an exception that is still pending.
Reference: docs/dependencies.md (policy), openspec/changes/m0-markets-core/design.md.

Decision order for one package: ``License-Expression`` (``OR`` picks the best alternative, ``AND``
the worst), else classifiers (all must pass), else the first lines of the ``License`` text.
Denied licences (GPL, AGPL, non-commercial, ...) can never be excepted. Unknown licences and LGPL
pass only through a row in the exceptions table whose last column is not marked "pending".

Run: ``python tools/licence_check.py [--path SITE_PACKAGES ...] [--verbose]``.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from importlib.metadata import Distribution, distributions
from pathlib import Path

ALLOWED, CARE, APPROVAL, UNKNOWN, DENIED = range(5)
LABELS = {
    ALLOWED: "allowed",
    CARE: "allowed with care",
    APPROVAL: "needs human approval",
    UNKNOWN: "unknown licence",
    DENIED: "not allowed",
}

ALLOWED_IDS = {
    "mit", "mit-0", "bsd", "bsd-2-clause", "bsd-3-clause", "0bsd", "isc",
    "apache-2.0", "apache", "psf-2.0", "python-2.0", "python-2.0.1", "psf", "zlib", "cc0-1.0",
    "unlicense", "matplotlib",
}  # fmt: skip
CARE_IDS = {"mpl-2.0"}
DENIED_PREFIXES = (
    "gpl", "agpl", "sspl", "busl", "bsl-1.1", "polyform-noncommercial", "cc-by-nc", "cc-by-nd",
    "elastic", "commons-clause",
)  # fmt: skip
APPROVAL_PREFIXES = ("lgpl",)

CLASSIFIERS = {
    "mit license": ALLOWED,
    "bsd license": ALLOWED,
    "apache software license": ALLOWED,
    "isc license (iscl)": ALLOWED,
    "python software foundation license": ALLOWED,
    "zlib/libpng license": ALLOWED,
    "the unlicense (unlicense)": ALLOWED,
    "cc0 1.0 universal (cc0 1.0) public domain dedication": ALLOWED,
    "public domain": ALLOWED,
    "mozilla public license 2.0 (mpl 2.0)": CARE,
}

# Ordered patterns for free text; the more restrictive categories are tested first.
TEXT_PATTERNS: list[tuple[int, str]] = [
    (DENIED, r"affero|\bagpl\b|non-?commercial|\bsspl\b|business source|commons clause|elastic"),
    (APPROVAL, r"lesser general public|\blgpl\b"),
    (DENIED, r"general public license|\bgpl\b"),
    (CARE, r"mozilla public license|\bmpl\b"),
    (ALLOWED, r"\bmit\b|\bbsd\b|apache|\bisc\b|python software foundation|\bpsf\b|zlib|matplotlib"),
]


@dataclass(frozen=True)
class Verdict:
    package: str
    version: str
    licence: str
    rank: int
    source: str  # expression | classifier | text | none

    @property
    def label(self) -> str:
        return LABELS[self.rank]


def normalise_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def classify_id(identifier: str) -> int:
    """Category of one SPDX-like identifier such as ``BSD-3-Clause`` or ``GPL-3.0-or-later``."""
    key = identifier.strip().lower().rstrip("+")
    if key in ALLOWED_IDS:
        return ALLOWED
    if key in CARE_IDS:
        return CARE
    if key.startswith(APPROVAL_PREFIXES):
        return APPROVAL
    if key.startswith(DENIED_PREFIXES):
        return DENIED
    return UNKNOWN


def classify_expression(expression: str) -> int:
    """Evaluate an SPDX expression: ``OR`` takes the best branch, ``AND`` the worst."""
    tokens = re.findall(r"\(|\)|[^\s()]+", expression)
    position = 0

    def parse_or() -> int:
        nonlocal position
        ranks = [parse_and()]
        while position < len(tokens) and tokens[position].upper() == "OR":
            position += 1
            ranks.append(parse_and())
        return min(ranks)

    def parse_and() -> int:
        nonlocal position
        ranks = [parse_atom()]
        while position < len(tokens) and tokens[position].upper() == "AND":
            position += 1
            ranks.append(parse_atom())
        return max(ranks)

    def parse_atom() -> int:
        nonlocal position
        if position >= len(tokens):
            return UNKNOWN
        token = tokens[position]
        position += 1
        if token == "(":
            rank = parse_or()
            if position < len(tokens) and tokens[position] == ")":
                position += 1
            return rank
        rank = classify_id(token)
        if position + 1 < len(tokens) and tokens[position].upper() == "WITH":
            position += 2  # "WITH <exception>" does not make the licence more permissive
        return rank

    rank = parse_or()
    return rank if position >= len(tokens) else max(rank, UNKNOWN)


def classify_text(text: str) -> int:
    head = " ".join(text.lower().split())[:400]
    for rank, pattern in TEXT_PATTERNS:
        if re.search(pattern, head):
            return rank
    return UNKNOWN


def classify_distribution(dist: Distribution) -> Verdict:
    meta = dist.metadata
    name, version = meta["Name"] or "?", dist.version or "?"
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return Verdict(name, version, expression, classify_expression(expression), "expression")
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::") and "OSI Approved" not in c.split("::")[-1]
    ]
    classifiers = [c for c in classifiers if c]
    if classifiers:
        ranks = []
        for classifier in classifiers:
            known = CLASSIFIERS.get(classifier.lower())
            ranks.append(known if known is not None else classify_text(classifier))
        return Verdict(name, version, "; ".join(classifiers), max(ranks), "classifier")
    text = (meta.get("License") or "").strip()
    if text and text.upper() != "UNKNOWN":
        return Verdict(name, version, " ".join(text.split())[:60], classify_text(text), "text")
    return Verdict(name, version, "(none declared)", UNKNOWN, "none")


@dataclass(frozen=True)
class Exceptions:
    approved: frozenset[str]
    pending: frozenset[str]


def read_exceptions(policy: Path) -> Exceptions:
    """Rows of the "Reviewed exceptions" table; a "pending" approval column is not approved."""
    approved: set[str] = set()
    pending: set[str] = set()
    if not policy.is_file():
        return Exceptions(frozenset(), frozenset())
    in_table = False
    for line in policy.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_table = line.strip().lower() == "## reviewed exceptions"
            continue
        if not in_table or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0] or set(cells[0]) <= {"-", ":"} or cells[0] == "Package":
            continue
        name = normalise_name(re.split(r"[\s(]", cells[0].strip("* "), maxsplit=1)[0])
        (pending if not cells[-1] or "pending" in cells[-1].lower() else approved).add(name)
    return Exceptions(frozenset(approved), frozenset(pending))


def evaluate(verdicts: list[Verdict], exceptions: Exceptions) -> list[str]:
    """Return one message per policy violation (empty list means the environment passes)."""
    problems: list[str] = []
    for v in sorted(verdicts, key=lambda x: x.package.lower()):
        key = normalise_name(v.package)
        if v.rank <= CARE:
            continue
        where = f"{v.package} {v.version} [{v.licence}]"
        if v.rank == DENIED:
            problems.append(f"{where}: {v.label}; exceptions cannot override this")
        elif key in exceptions.approved:
            continue
        elif key in exceptions.pending:
            problems.append(f"{where}: exception recorded but approval is still pending")
        else:
            problems.append(
                f"{where}: {v.label}; add a reviewed row to docs/dependencies.md or remove it"
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--path", action="append", help="site-packages directory (default: env)")
    parser.add_argument("--policy", default=None, help="path to docs/dependencies.md")
    parser.add_argument("--verbose", action="store_true", help="list every package")
    args = parser.parse_args(argv)

    policy = Path(args.policy) if args.policy else Path(__file__).resolve().parent.parent
    policy = policy if policy.suffix == ".md" else policy / "docs" / "dependencies.md"
    dists = distributions(path=args.path) if args.path else distributions()
    verdicts = [
        v for v in map(classify_distribution, dists) if normalise_name(v.package) != "tuulivahti"
    ]
    if args.verbose:
        for v in sorted(verdicts, key=lambda x: x.package.lower()):
            print(f"{v.package:28} {v.version:12} {v.label:22} {v.licence}")
    problems = evaluate(verdicts, read_exceptions(policy))
    for problem in problems:
        print(f"LICENCE {problem}")
    print(f"licence check: {len(verdicts)} package(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
