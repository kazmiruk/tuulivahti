"""Markdown report for registry matching gaps.

Reference: openspec/changes/m1-weather-and-fleet/specs/wind-registry/spec.md.
"""

from __future__ import annotations

from tuulivahti.registry.match import RegistryMatchReport


def render_match_report(report: RegistryMatchReport) -> str:
    lines = [
        "# Registry match report",
        "",
        f"- Matched pairs: **{report.matched}**",
        f"- Energiavirasto only: **{report.ev_only}**",
        f"- Suomen Uusiutuvat only: **{report.uu_only}**",
        "",
    ]
    if report.ev_only_rows:
        lines.extend(["## Energiavirasto without Uusiutuvat match", ""])
        for row in sorted(
            report.ev_only_rows,
            key=lambda r: float(r.get("capacity_mw") or 0.0),
            reverse=True,
        )[:50]:
            cap = row.get("capacity_mw")
            lines.append(f"- {row.get('source_name')} ({cap} MW)")
        if len(report.ev_only_rows) > 50:
            lines.append(f"- … and {len(report.ev_only_rows) - 50} more")
        lines.append("")
    if report.uu_only_rows:
        lines.extend(["## Suomen Uusiutuvat without Energiavirasto match", ""])
        for row in sorted(
            report.uu_only_rows,
            key=lambda r: float(r.get("capacity_mw") or 0.0),
            reverse=True,
        )[:50]:
            cap = row.get("capacity_mw")
            lines.append(f"- {row.get('source_name')} ({cap} MW)")
        if len(report.uu_only_rows) > 50:
            lines.append(f"- … and {len(report.uu_only_rows) - 50} more")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
