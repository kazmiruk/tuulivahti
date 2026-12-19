"""Static HTML for the M5 Fingrid benchmark (preliminary slice).

Purpose: publish the same headline numbers as `reports/fingrid_benchmark.md` for sharing.
Inputs: structured dicts from `engine/fingrid_benchmark.run_evaluate`.
Outputs: minimal HTML string.
Explained in: openspec/changes/m5-fingrid-benchmark/explainer.md and docs/benchmark.md.
"""

from __future__ import annotations

import html as html_lib


def render(
    *,
    preliminary: bool,
    live_months: int,
    ramp_count: int,
    accuracy_rows: list[dict],
    euro_rows: list[dict],
    skill_ci_rows: list[dict],
) -> str:
    status = "PRELIMINARY" if preliminary else "replay"
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        "<title>Tuulivahti Fingrid benchmark</title>",
        '<meta charset="utf-8"/>',
        "<style>",
        "body{font-family:system-ui,sans-serif;max-width:56rem;margin:2rem auto;padding:0 1rem;}",
        "table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:0.92rem;}",
        "th,td{border:1px solid #ccc;padding:0.35rem 0.5rem;text-align:right;}",
        "th:first-child,td:first-child{text-align:left;}",
        ".note{color:#444;}",
        "</style>",
        "</head>",
        "<body>",
        "<h1>Fingrid benchmark</h1>",
        f'<p class="note">Status: <strong>{status}</strong>; live FG-RT months={live_months}; '
        f"ramp events={ramp_count}. TV-KF is replay nowcast; costs are hypothetical.</p>",
        "<h2>Accuracy by horizon (% of capacity)</h2>",
        "<table><thead><tr><th>lead (min)</th><th>competitor</th><th>n</th>"
        "<th>MAE % cap</th><th>skill vs FG-RT</th></tr></thead><tbody>",
    ]
    for row in accuracy_rows:
        lines.append(
            f"<tr><td>{row['lead_min']}</td><td>{html_lib.escape(row['competitor'])}</td>"
            f"<td>{row['n']}</td><td>{row['mae_pct_capacity']:.2f}</td>"
            f"<td>{row['skill_vs_fg_rt']:.3f}</td></tr>"
        )
    lines.append("</tbody></table>")
    if euro_rows:
        lines += [
            "<h2>Euros (national, FG-RT overlap window)</h2>",
            "<table><thead><tr><th>spread €/MWh</th><th>variant</th>"
            "<th>cost €/MW·y</th><th>share saved vs fg-da</th></tr></thead><tbody>",
        ]
        for row in euro_rows:
            lines.append(
                f"<tr><td>{row['spread']:.0f}</td><td>{html_lib.escape(row['variant'])}</td>"
                f"<td>{row['cost_per_mw_year']:.0f}</td>"
                f"<td>{row['share_saved_pct']:.1f}</td></tr>"
            )
        lines.append("</tbody></table>")
    if skill_ci_rows:
        lines.append("<h2>TV-KF daily MAE gain vs FG-RT (95 % interval, MW)</h2><ul>")
        for row in skill_ci_rows:
            lines.append(
                f"<li>{row['lead_min']} min: [{row['skill_mae_diff_mw_low']:.1f}, "
                f"{row['skill_mae_diff_mw_high']:.1f}]</li>"
            )
        lines.append("</ul>")
    lines += [
        "<h2>Limitations</h2>",
        "<ul>",
        "<li>Headline live claims need ≥3 live months and ≥30 ramps.</li>",
        "<li>FG-RT snapshots are short; euro window is the overlap only.</li>",
        "<li>No satellite TV-NS/TV-FULL yet; early warning and extra HTML sections pending.</li>",
        "</ul>",
        "</body></html>",
    ]
    return "\n".join(lines) + "\n"
