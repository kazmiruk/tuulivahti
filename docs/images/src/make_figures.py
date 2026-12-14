"""Generate the explanatory figures in docs/images/.

Purpose: every figure in the docs and explainers is produced here, so numbers in
figures match the text and can be regenerated when logic changes.
Inputs: docs/images/src/nordics.geojson (Natural Earth 1:50m countries, public domain).
Outputs: docs/images/*.svg
Run: python docs/images/src/make_figures.py
Explained in: docs/explainers/README.md (figure rules) and the explainers that embed each figure.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.patches import Polygon, Rectangle  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE.parent
RNG = np.random.default_rng(42)
PREVIEW = None  # set to a Path to also write PNG previews

plt.rcParams.update({
    "svg.fonttype": "none",
    "font.family": "sans-serif",
    "font.size": 10,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "savefig.facecolor": "white",
})
C = {"fg": "#1f77b4", "td": "#d62728", "act": "#222222", "bg": "#7f7f7f", "amv": "#2ca02c", "own": "#ff7f0e", "grid": "#e5e5e5"}
ILLUS = "Illustrative synthetic data"


def save(fig, name):
    fig.savefig(OUT / f"{name}.svg", bbox_inches="tight", dpi=110)
    if PREVIEW:
        fig.savefig(PREVIEW / f"{name}.png", bbox_inches="tight", dpi=80)
    plt.close(fig)
    print("wrote", name)


# ---------- map helpers ----------
def load_countries():
    return json.loads((HERE / "nordics.geojson").read_text())["features"]


def draw_countries(ax, highlight="Finland"):
    for f in load_countries():
        name = f["properties"]["name"]
        for poly in f["geometry"]["coordinates"]:
            ring = np.array(poly[0])
            ax.add_patch(Polygon(ring, closed=True, facecolor="#dbe9f6" if name == highlight else "#f0f0f0",
                                 edgecolor="#9a9a9a", lw=0.5, zorder=1))


def map_axes(ax, lon=(5, 38), lat=(54, 72)):
    ax.set_xlim(*lon); ax.set_ylim(*lat)
    ax.set_aspect(1 / math.cos(math.radians(np.mean(lat))))
    ax.set_xlabel("Longitude °E"); ax.set_ylabel("Latitude °N")
    ax.grid(color=C["grid"], lw=0.5, zorder=0)


def km_to_deg(lat, dx_km, dy_km):
    return dx_km / (111.32 * math.cos(math.radians(lat))), dy_km / 110.57


# ---------- 1. information freshness ----------
def information_freshness():
    rows = [("Fingrid actual wind production\n(every 3 min)", 3, 6, C["act"]),
            ("Own vectors from images\n(every 10 min, ~15 min to output)", 15, 25, C["own"]),
            ("EUMETSAT AMVs\n(every 30 min, ~15 min latency)", 15, 45, C["amv"]),
            ("ECMWF forecast background\n(4 runs/day, ~7 h to availability)", 7 * 60, 13 * 60, C["bg"])]
    fig, ax = plt.subplots(figsize=(8, 3.6))
    for i, (lab, lo, hi, col) in enumerate(rows):
        ax.barh(i, hi - lo, left=lo, height=0.5, color=col, alpha=0.85)
        ax.text(hi * 1.12, i, f"{lo if lo < 60 else lo / 60:g}{' min' if lo < 60 else ' h'} – {hi if hi < 60 else hi / 60:g}{' min' if hi < 60 else ' h'}", va="center", fontsize=8)
    ax.set_xscale("log"); ax.set_xlim(2, 2500)
    ax.set_xticks([3, 10, 30, 60, 180, 360, 720]); ax.set_xticklabels(["3 min", "10 min", "30 min", "1 h", "3 h", "6 h", "12 h"])
    ax.set_yticks(range(len(rows))); ax.set_yticklabels([r[0] for r in rows], fontsize=8)
    ax.set_xlabel("Age of the freshest available information (range over a day)")
    ax.set_title("Weather models are hours old; satellites and production data are minutes old")
    ax.grid(axis="x", color=C["grid"], lw=0.5)
    fig.text(0.99, -0.08, "Latencies for ECMWF and EUMETSAT are assumptions until measured (V3, V5c)", ha="right", fontsize=7, color="#777")
    save(fig, "information-freshness")


# ---------- 2. lead time concept ----------
def lead_time_concept():
    hours = np.arange(8, 12.51, 0.25)
    actual = np.where(hours < 10.5, 3000, np.where(hours < 11.5, 3000 - 1200 * (hours - 10.5), 1800))
    issue = np.arange(8, 11.01, 1 / 12)
    fg = np.where(issue < 10 + 5 / 60, 50, 1150)
    td = np.clip(np.where(issue < 9 + 20 / 60, 150 + 150 * (issue - 8), 650 + 450 * (issue - 9.33) / 0.92), 0, 1180)
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 6), sharex=True, gridspec_kw={"height_ratios": [1, 1.2]})
    a1.plot(hours, actual, color=C["act"], lw=2, label="Actual wind production")
    a1.axvspan(10.5, 11.5, color="#fde0dd", label="Ramp: −1 200 MW in 60 min")
    a1.set_ylabel("MW"); a1.legend(frameon=False, fontsize=8, loc="lower left"); a1.set_title("Who sees the ramp first?")
    a2.step(issue, fg, where="post", color=C["fg"], lw=2, label="FG-RT (Fingrid rolling forecast)")
    a2.plot(issue, td, color=C["td"], lw=2, label="TV-FULL (Tuulivahti)")
    a2.axhline(600, color="k", ls="--", lw=1); a2.text(10.6, 620, "Detection threshold: 50% of ramp", fontsize=8)
    a2.axvline(9 + 20 / 60, color=C["td"], ls=":"); a2.axvline(10 + 5 / 60, color=C["fg"], ls=":")
    a2.annotate("", xy=(10 + 5 / 60, 900), xytext=(9 + 20 / 60, 900), arrowprops=dict(arrowstyle="<->"))
    a2.text(9.45, 940, "Lead-time gain 45 min", fontsize=9)
    a2.set_ylabel("Forecast drop for 10:30–11:30, MW"); a2.set_xlabel("Issue time of the forecast")
    a2.set_xticks(np.arange(8, 13, 0.5)); a2.set_xticklabels([f"{int(h):02d}:{int(h % 1 * 60):02d}" for h in np.arange(8, 13, 0.5)])
    a2.legend(frameon=False, fontsize=8, loc="upper left")
    fig.text(0.99, 0.01, ILLUS, ha="right", fontsize=7, color="#777")
    save(fig, "lead-time-concept")


# ---------- 3. region map with boxes, clusters and upwind sector ----------
CLUSTERS = {"Ostrobothnia coast": (21.8, 63.3), "Bothnian Bay": (25.0, 64.9), "Satakunta": (21.6, 61.6),
            "Kainuu": (27.6, 64.2), "Lapland": (25.0, 66.6)}


def region_map():
    fig, ax = plt.subplots(figsize=(7, 7.5))
    draw_countries(ax); map_axes(ax)
    ax.add_patch(Rectangle((10, 57), 25, 14, fill=False, ec="#444", ls="--", lw=1.2, zorder=3))
    ax.text(10.3, 70.5, "Extended box (weather and satellite inputs)", fontsize=8)
    ax.add_patch(Rectangle((19, 59), 13, 12, fill=False, ec=C["fg"], lw=1.2, zorder=3))
    ax.text(19.3, 59.3, "Finland box", fontsize=8, color=C["fg"])
    for name, (lo, la) in CLUSTERS.items():
        ax.plot(lo, la, "o", color=C["td"], ms=7, zorder=4); ax.text(lo + 0.3, la + 0.15, name, fontsize=8, zorder=4)
    lo, la = CLUSTERS["Ostrobothnia coast"]
    r = 300.0
    pts = [(lo, la)]
    for b in np.linspace(225, 315, 30):  # wind from west: upwind sector centred on 270° (west)
        dx, dy = r * math.sin(math.radians(b)), r * math.cos(math.radians(b))
        dlo, dla = km_to_deg(la, dx, dy); pts.append((lo + dlo, la + dla))
    ax.add_patch(Polygon(pts, closed=True, fc=C["amv"], alpha=0.25, ec=C["amv"], zorder=2))
    ax.text(14.6, 63.6, "Upwind sector\n300 km, ±45°\n(wind from west)", fontsize=8, color="#1b6e1b")
    ax.set_title("Where the system looks: Finland, the extended box and wind clusters")
    fig.text(0.99, 0.01, "Cluster locations illustrative; borders: Natural Earth", ha="right", fontsize=7, color="#777")
    save(fig, "region-map")


# ---------- 4. viewing zenith map ----------
def zenith(lat, lon, sublon=0.0):
    R, H = 6371.0, 35786.0
    p, d = np.radians(lat), np.radians(lon - sublon)
    cg = np.cos(p) * np.cos(d); r = R + H
    s = np.sqrt(R * R + r * r - 2 * R * r * cg)
    return np.degrees(np.arccos((r * cg - R) / s))


def viewing_zenith_map():
    lon, lat = np.meshgrid(np.linspace(5, 38, 200), np.linspace(54, 72, 200))
    z = zenith(lat, lon)
    fig, ax = plt.subplots(figsize=(7, 7))
    draw_countries(ax); map_axes(ax)
    cs = ax.contour(lon, lat, z, levels=[60, 65, 70, 75, 80], colors="#b2182b", linewidths=1, zorder=3)
    ax.clabel(cs, fmt=lambda v: f"{v:.0f}° (pixel ×{1 / math.cos(math.radians(v)):.1f})", fontsize=8)
    for name, la, lo in [("Helsinki", 60.2, 24.9), ("Oulu", 65.0, 25.5), ("Utsjoki", 69.9, 27.0)]:
        ax.plot(lo, la, "k.", zorder=4); ax.text(lo + 0.3, la - 0.4, f"{name}: {zenith(la, lo):.0f}°", fontsize=8, zorder=4)
    ax.set_title("Meteosat (0°) sees Finland at a grazing angle\nviewing zenith angle and pixel stretch ≈ 1/cos")
    save(fig, "viewing-zenith-map")


# ---------- 5. as-of snapshots ----------
def asof_snapshots():
    issue = np.arange(-26, -0.24, 0.25)  # hours relative to target 14:00
    actual = 2600.0
    path = 3100 + np.cumsum(RNG.normal(0, 25, issue.size))
    w = np.clip((issue + 4.5) / 4.5, 0, 1) ** 1.5
    fc = path * (1 - w) + actual * w + RNG.normal(0, 15, issue.size) * (1 - w)
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.step(issue, fc, where="post", color=C["fg"], label="Fingrid forecast for 14:00, as issued (snapshots)")
    ax.axhline(actual, color=C["act"], lw=2, label="Actual production at 14:00")
    ax.plot(-26, fc[0], "s", color="#555"); ax.text(-25.6, fc[0] + 70, "Day-ahead (246), issued D-1 12:00", fontsize=8)
    i2 = np.argmin(abs(issue + 2)); ax.plot(issue[i2], fc[i2], "o", color=C["td"])
    ax.annotate(f"What was known 2 h ahead: {fc[i2]:.0f} MW", xy=(issue[i2], fc[i2]), xytext=(-15, fc[i2] - 120),
                arrowprops=dict(arrowstyle="->", color=C["td"]), fontsize=8, color=C["td"])
    ax.plot(issue[-1], fc[-1], "o", color="#555")
    ax.annotate(f"What history shows after overwrite: {fc[-1]:.0f} MW", xy=(issue[-1], fc[-1]), xytext=(-15, actual + 60),
                arrowprops=dict(arrowstyle="->"), fontsize=8)
    ax.set_xlabel("Issue time, hours before delivery"); ax.set_ylabel("MW")
    ax.set_title("Why snapshots: an overwritten history hides how wrong the forecast was in advance")
    ax.legend(frameon=False, fontsize=8, loc="upper right")
    fig.text(0.99, 0.01, ILLUS, ha="right", fontsize=7, color="#777")
    save(fig, "asof-snapshots")


# ---------- 6. settlement example ----------
def settlement_example():
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.6), sharey=True)
    for ax, (pimb, title) in zip(axes, [(150, "System short: imbalance price 150 €/MWh"), (20, "System long: imbalance price 20 €/MWh")]):
        sale, imb = 250 * 60, -25 * pimb
        total, perfect = sale + imb, 225 * 60
        ax.bar(0, sale, color="#9ecae1"); ax.text(0, sale + 200, f"{sale:,.0f}", ha="center", fontsize=8)
        ax.bar(1, imb, bottom=sale, color="#fc9272"); ax.text(1, sale + imb / 2, f"{imb:,.0f}", ha="center", va="center", fontsize=8)
        ax.bar(2, total, color="#3182bd"); ax.text(2, total + 200, f"{total:,.0f}", ha="center", fontsize=8)
        ax.bar(3, perfect, color="#bdbdbd"); ax.text(3, perfect + 200, f"{perfect:,.0f}", ha="center", fontsize=8)
        diff = total - perfect
        ax.set_title(f"{title}\n{'cost' if diff < 0 else 'gain'} vs perfect forecast: {abs(diff):,.0f} €", fontsize=9)
        ax.set_xticks(range(4)); ax.set_xticklabels(["Day-ahead\nsale\n250 MWh × 60 €", "Imbalance\n−25 MWh\n× price", "Revenue", "Perfect\nforecast\n225 MWh × 60 €"], fontsize=8)
    axes[0].set_ylabel("€ for one 15-minute interval")
    fig.suptitle("Same forecast error (−25 MWh), different cost: it depends on the system's direction", fontsize=10, y=1.06)
    save(fig, "settlement-example")


# ---------- 7. NWP availability ----------
def nwp_availability():
    fig, ax = plt.subplots(figsize=(8, 3.2))
    runs = [-6, 0, 6, 12]
    for i, b in enumerate(runs):
        ax.add_patch(Rectangle((b, i - 0.3), 7, 0.6, color="#c6dbef"))
        ax.add_patch(Rectangle((b + 6, i - 0.3), 2, 0.6, color="#6baed6", alpha=0.6))
        ax.text(b + 0.1, i, f"{b % 24:02d} UTC run", va="center", fontsize=8)
        ax.plot(b + 7, i, "v", color="k")
    ax.axvline(6, color=C["td"], ls="--"); ax.text(6.1, 3.45, "Cycle at 06:00 uses the 18 UTC run (12 h old)", color=C["td"], fontsize=8)
    ax.axvline(13, color=C["fg"], ls="--"); ax.text(13.1, -0.75, "Cycle at 13:00 uses the 00 UTC run", color=C["fg"], fontsize=8)
    ax.set_yticks([]); ax.set_ylim(-1, 3.8); ax.set_xlim(-7, 20)
    ax.set_xticks(range(-6, 21, 3)); ax.set_xticklabels([f"{h % 24:02d}" for h in range(-6, 21, 3)])
    ax.set_xlabel("Hour UTC (base time → availability ▼; dark band = assumed 6–8 h availability window, V3)")
    ax.set_title("A model run exists hours after its base time — the background is always old")
    save(fig, "nwp-availability")


# ---------- 8. anticyclone: raw averaging vs residual analysis ----------
def vortex(x, y, cx, cy, vmax, R):
    dx, dy = x - cx, y - cy; r = np.hypot(dx, dy) + 1e-9
    vt = vmax * (r / R) * np.exp(0.5 * (1 - (r / R) ** 2))
    return vt * dy / r, -vt * dx / r  # clockwise (anticyclone, northern hemisphere)


def anticyclone_comparison():
    g = np.arange(-450, 451, 15.0); X, Y = np.meshgrid(g, g)
    ut, vt = vortex(X, Y, 0, 0, 12, 220)
    ub, vb = vortex(X, Y, 50, -30, 10.5, 240)  # model: displaced and 12% weaker
    r = np.hypot(X, Y); ang = np.degrees(np.arctan2(Y, X))
    cloud = (r > 230) & (r < 420) & ((ang > 100) | (ang < -100))  # clouds only on the western edge
    ox, oy = X[cloud][::4], Y[cloud][::4]
    uo, vo = vortex(ox, oy, 0, 0, 12, 220)
    uo = uo + RNG.normal(0, 1, ox.size); vo = vo + RNG.normal(0, 1, oy.size)
    # raw inverse-distance averaging (power 2)
    d = np.hypot(X[..., None] - ox, Y[..., None] - oy) + 1
    w = 1 / d ** 2; ui = (w * uo).sum(-1) / w.sum(-1); vi = (w * vo).sum(-1) / w.sum(-1)
    # residual optimal interpolation with Gaussian kernel
    L, sb, so = 75.0, 2.0, 1.0
    ubo, vbo = vortex(ox, oy, 50, -30, 10.5, 240)
    ru, rv = uo - ubo, vo - vbo
    dd = np.hypot(ox[:, None] - ox, oy[:, None] - oy)
    B = sb ** 2 * np.exp(-dd ** 2 / (2 * L ** 2)); A = B + so ** 2 * np.eye(ox.size)
    k = sb ** 2 * np.exp(-d ** 2 / (2 * L ** 2))
    ua = ub + k @ np.linalg.solve(A, ru); va = vb + k @ np.linalg.solve(A, rv)
    sp = lambda u, v: np.hypot(u, v)
    clear = r < 180
    rm = lambda u, v: float(np.sqrt(np.mean(((u - ut) ** 2 + (v - vt) ** 2)[clear])))
    fig, axes = plt.subplots(1, 4, figsize=(15, 4.4))
    panels = [("True wind", ut, vt), (f"Model background (displaced, weaker)\nclear-centre error {rm(ub, vb):.1f} m/s", ub, vb),
              (f"Averaging observed vectors\nclear-centre error {rm(ui, vi):.1f} m/s", ui, vi),
              (f"Correcting the model (residuals)\nclear-centre error {rm(ua, va):.1f} m/s", ua, va)]
    for ax, (t, u, v) in zip(axes, panels):
        im = ax.pcolormesh(X, Y, sp(u, v), vmin=0, vmax=14, cmap="viridis", shading="auto", rasterized=True)
        s = slice(None, None, 5); ax.quiver(X[s, s], Y[s, s], u[s, s], v[s, s], color="w", scale=200, width=0.004)
        ax.plot(ox, oy, ".", color="#ff7f0e", ms=2)
        ax.add_patch(plt.Circle((0, 0), 180, fill=False, ec="w", ls="--"))
        ax.set_title(t, fontsize=9); ax.set_aspect("equal"); ax.set_xticks([]); ax.set_yticks([])
    fig.colorbar(im, ax=axes, shrink=0.8, label="Wind speed, m/s")
    fig.text(0.5, -0.02, "Orange dots: cloud vectors (western edge only). Dashed circle: clear-sky centre. " + ILLUS,
             ha="center", fontsize=8, color="#555")
    save(fig, "anticyclone-comparison")


# ---------- 9. weights vs distance ----------
def weights_vs_distance():
    d = np.linspace(1, 400, 400)
    idw = np.ones_like(d)
    idw_bg = (1 / d ** 2) / (1 / d ** 2 + 1 / 50 ** 2)
    oi = 0.8 * np.exp(-d ** 2 / (2 * 75 ** 2))
    fig, ax = plt.subplots(figsize=(7, 3.8))
    ax.plot(d, idw, color=C["bg"], lw=2, label="1/d² averaging, normalised (no background)")
    ax.plot(d, idw_bg, color=C["fg"], lw=2, label="1/d² with a background term (weight ≙ 50 km)")
    ax.plot(d, oi, color=C["td"], lw=2, label="Residual OI, Gaussian L = 75 km, σ_b = 2, σ_o = 1")
    for x in (50, 150, 300):
        ax.axvline(x, color=C["grid"], lw=1)
    ax.set_xlabel("Distance from the only observation, km"); ax.set_ylabel("Share of its correction applied")
    ax.set_title("How much does one distant observation move the estimate?")
    ax.legend(frameon=False, fontsize=8, loc="center right"); ax.set_ylim(-0.03, 1.05)
    save(fig, "weights-vs-distance")


# ---------- 10. Kalman example ----------
def kalman_example():
    tau, step, s2c = 90.0, 10.0, 4.0
    times = np.arange(0, 181, 10)  # minutes after 09:50
    r, v = 0.0, 4.0; R, V = [], []
    for tm in times:
        if tm > 0:
            a = math.exp(-step / tau); r *= a; v = a * a * v + (1 - a * a) * s2c
        if tm == 10:   # 10:00 own vector +3, sigma 2
            k = v / (v + 4); r += k * (3 - r); v *= (1 - k)
        if tm == 40:   # 10:30 AMV +2, sigma 1
            k = v / (v + 1); r += k * (2 - r); v *= (1 - k)
        R.append(r); V.append(v)
    R, S = np.array(R), np.sqrt(V)
    fig, ax = plt.subplots(figsize=(8, 3.8))
    ax.fill_between(times, R - S, R + S, color="#fcbba1", alpha=0.6, label="± σ (uncertainty)")
    ax.plot(times, R, color=C["td"], lw=2, marker="o", ms=3, label="Estimated correction to the model")
    ax.plot(10, 3, "s", color=C["own"], label="Own vector +3 m/s (σ 2)"); ax.plot(40, 2, "D", color=C["amv"], label="AMV +2 m/s (σ 1)")
    ax.set_xticks(times[::3]); ax.set_xticklabels([f"{9 + (50 + m) // 60:02d}:{(50 + m) % 60:02d}" for m in times[::3]])
    ax.set_ylabel("Wind correction, m/s"); ax.set_xlabel("Time")
    ax.set_title("Kalman cycle: observations pull the estimate, silence lets it fade (τ = 90 min)")
    ax.legend(frameon=False, fontsize=8, loc="upper right"); ax.axhline(0, color="k", lw=0.5)
    save(fig, "kalman-example")


# ---------- 11. optical flow window ----------
def optical_flow_window():
    win = np.linspace(5, 45, 200); px = 6.0
    fig, ax = plt.subplots(figsize=(7, 3.8))
    for u, c in [(5, "#9ecae1"), (10, "#3182bd"), (15, "#08519c")]:
        ax.plot(win, u * win * 60 / 1000 / px, color=c, lw=2, label=f"{u} m/s")
    ax.axhspan(0, 1.5, color="#fee0d2", alpha=0.7); ax.text(6, 0.6, "Shift < 1.5 pixels: noise dominates", fontsize=8)
    ax.axvspan(30, 45, color="#e5f5e0", alpha=0.7); ax.text(31, 5.5, "Clouds change shape", fontsize=8)
    ax.axvspan(20, 30, color="#fff7bc", alpha=0.5); ax.text(20.5, 6.3, "Chosen\nwindow", fontsize=8)
    ax.set_xlabel("Time between the two images, min"); ax.set_ylabel("Cloud shift, pixels (≈6 km over Finland)")
    ax.set_title("Why own vectors use a 20–30 min window, updated every 10 min")
    ax.legend(frameon=False, fontsize=8, title="Wind speed", loc="upper left")
    save(fig, "optical-flow-window")


# ---------- 12. wind profile ----------
def wind_profile():
    z = np.linspace(10, 250, 200)
    fig, ax = plt.subplots(figsize=(5.5, 4.5))
    for a, lab, c in [(0.14, "α = 0.14 (well mixed, daytime)", C["fg"]), (0.25, "α = 0.25", "#9467bd"), (0.4, "α = 0.40 (stable night)", C["td"])]:
        u = 4 * (z / 10) ** a; ax.plot(u, z, color=c, lw=2, label=lab)
        ax.text(4 * 15 ** a + 0.2, 150, f"{4 * 15 ** a:.1f}", color=c, fontsize=8, va="center")
    ax.axhspan(100, 200, color="#f0f0f0"); ax.text(0.4, 205, "Turbine rotors (100–200 m)", fontsize=8)
    ax.plot(4, 10, "ko"); ax.text(4.3, 22, "4 m/s measured at 10 m", fontsize=8)
    ax.set_xlabel("Wind speed, m/s"); ax.set_ylabel("Height, m"); ax.set_xlim(0, 14)
    ax.set_title("Same surface wind, very different wind at hub height")
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    save(fig, "wind-profile")


# ---------- 13. power curve ----------
def power_curve():
    u = np.linspace(0, 28, 561)
    def P(x):
        x = np.asarray(x, float)
        p = np.clip((x ** 3 - 27) / (12 ** 3 - 27), 0, 1)
        return np.where((x < 3) | (x > 25), 0, p)
    p = P(u)
    el = np.where(p > 0.02, np.gradient(p, u) * u / np.maximum(p, 1e-9), np.nan)
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(7, 5.5), sharex=True)
    a1.plot(u, p * 100, color=C["fg"], lw=2); a1.set_ylabel("Power, % of rated")
    e8 = (P(8.8) / P(8) - 1) * 100
    a1.annotate(f"+10% wind at 8 m/s → +{e8:.0f}% power", xy=(8.8, P(8.8) * 100), xytext=(13, 25), arrowprops=dict(arrowstyle="->"), fontsize=8)
    for x, t in [(3, "cut-in"), (12, "rated"), (25, "cut-out")]:
        a1.axvline(x, color=C["grid"]); a1.text(x + 0.2, 103, t, fontsize=8)
    a1.set_title("Where wind errors matter: the steep part of the power curve")
    a2.plot(u, el, color=C["td"], lw=2); a2.axhline(1, color=C["grid"])
    a2.set_ylabel("% power error per\n1% wind error"); a2.set_xlabel("Hub-height wind speed, m/s"); a2.set_ylim(0, 6)
    fig.text(0.99, 0.01, "Generic turbine, illustrative", ha="right", fontsize=7, color="#777")
    save(fig, "power-curve")


# ---------- 14. nowcast deviation ----------
def nowcast_deviation():
    t = np.arange(12, 16.01, 0.25)
    fgrt = 3000 - 20 * (t - 12)
    actual = np.where(t < 13.75, fgrt + RNG.normal(0, 30, t.size), fgrt - 420 + RNG.normal(0, 30, t.size))
    p50 = np.where(t < 13.5, fgrt - 30, fgrt - 380)
    band = 60 + 70 * (t - 12)
    fig, ax = plt.subplots(figsize=(8, 3.8))
    ax.plot(t, fgrt, color=C["fg"], lw=2, label="FG-RT issued 12:00")
    ax.fill_between(t, p50 - band, p50 + band * 0.6, color="#fcbba1", alpha=0.6, label="Tuulivahti P10–P90")
    ax.plot(t, p50, color=C["td"], lw=2, label="Tuulivahti P50 (issued 12:00)")
    ax.plot(t, actual, color=C["act"], lw=1.5, ls="--", label="Actual (known later)")
    ax.set_xticks(np.arange(12, 16.01, 0.5)); ax.set_xticklabels([f"{int(h):02d}:{int(h % 1 * 60):02d}" for h in np.arange(12, 16.01, 0.5)])
    ax.set_ylabel("MW"); ax.set_title("The nowcast predicts the deviation from Fingrid's forecast, with uncertainty")
    ax.legend(frameon=False, fontsize=8, loc="lower left")
    fig.text(0.99, 0.01, ILLUS, ha="right", fontsize=7, color="#777")
    save(fig, "nowcast-deviation")


# ---------- 15. rolling origin ----------
def rolling_origin():
    fig, ax = plt.subplots(figsize=(8, 2.8))
    for i in range(5):
        ax.add_patch(Rectangle((0, i), 4 + i, 0.6, color="#c6dbef")); ax.add_patch(Rectangle((4 + i, i), 1, 0.6, color="#fc9272"))
    ax.add_patch(Rectangle((10, -1.2), 2, 0.6, color="#636363")); ax.text(10.1, -0.95, "final hold-out", color="w", fontsize=8)
    ax.text(0.1, 4.9, "train (only the past)", fontsize=8); ax.text(8.2, 4.9, "test", fontsize=8)
    ax.set_xlim(0, 12.5); ax.set_ylim(-1.5, 5.5); ax.set_yticks([]); ax.set_xlabel("Time (months)")
    ax.set_title("Rolling-origin evaluation: never train on the future; keep a final period untouched")
    save(fig, "rolling-origin")


# ---------- 16. bootstrap by day ----------
def bootstrap_by_day():
    n_days, per_day, phi = 60, 96, 0.97
    def simulate():
        e = np.empty((n_days, per_day))
        for d in range(n_days):
            x = RNG.normal(0, 1); day = RNG.normal(0, 0.5)
            for k in range(per_day):
                x = phi * x + RNG.normal(0, math.sqrt(1 - phi ** 2)); e[d, k] = x + day
        return e
    true_sd = np.std([simulate().mean() for _ in range(200)])
    e = simulate(); B = 1000
    iid = np.std([RNG.choice(e.ravel(), e.size).mean() for _ in range(B)])
    day = np.std([e[RNG.integers(0, n_days, n_days)].mean() for _ in range(B)])
    fig, ax = plt.subplots(figsize=(6, 3.6))
    vals = [iid, day, true_sd]; labels = ["Resample 15-min\nintervals", "Resample whole\ndays", "True spread\n(simulation)"]
    ax.bar(range(3), vals, color=["#fc9272", C["fg"], "#bdbdbd"])
    for i, v in enumerate(vals):
        ax.text(i, v * 1.03, f"{v:.3f}", ha="center", fontsize=8)
    ax.set_xticks(range(3)); ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylabel("Std. error of mean error")
    ax.set_title(f"Correlated errors: interval bootstrap is ~{true_sd / iid:.0f}× too confident\n(synthetic AR(1) errors, 60 days × 96 intervals)", fontsize=10)
    save(fig, "bootstrap-by-day")


# ---------- vector helpers: km plane around Finland ----------
LAT0, LON0 = 63.0, 24.0
XLIM, YLIM = (-260, 420), (-400, 840)  # km; covers Finland with a margin
WIND_SCALE = 7.0  # km of arrow per m/s on the maps


def to_km(lon, lat):
    """Equirectangular projection around (LON0, LAT0). Errors below 1 % over Finland."""
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    return (lon - LON0) * 111.32 * math.cos(math.radians(LAT0)), (lat - LAT0) * 110.57


def km_map(ax, shade=True):
    """Draw neighbouring countries with Finland highlighted, in km, with equal aspect."""
    for f in load_countries():
        name = f["properties"]["name"]
        for poly in f["geometry"]["coordinates"]:  # MultiPolygon: poly[0] is the outer ring
            x, y = to_km(np.array(poly[0])[:, 0], np.array(poly[0])[:, 1])
            ax.add_patch(Polygon(np.column_stack([x, y]), closed=True,
                                 facecolor=("#dbe9f6" if name == "Finland" else "#f0f0f0") if shade else "white",
                                 edgecolor="#9a9a9a", lw=0.5, zorder=1))
    ax.set_xlim(*XLIM); ax.set_ylim(*YLIM); ax.set_aspect("equal")
    ax.set_xticks([]); ax.set_yticks([])
    ax.plot([XLIM[1] - 170, XLIM[1] - 70], [YLIM[0] + 40] * 2, color="k", lw=2, zorder=5)
    ax.text(XLIM[1] - 120, YLIM[0] + 60, "100 km", ha="center", fontsize=7, zorder=5)


def synoptic_wind(x, y):
    """Model (background) 10 m wind: speed in m/s and direction the wind blows FROM in degrees.

    South-westerly over the west, westerly over the east, with a weak jet core. Illustrative.
    """
    frm = 235 + 35 * np.clip((x + 250) / 650, 0, 1)
    spd = 7 + 2.5 * np.exp(-((x - 100) ** 2 + (y - 250) ** 2) / (2 * 220 ** 2))
    return spd, frm


def to_uv(spd, frm):
    """Components of the wind (eastward u, northward v), i.e. where the air moves to."""
    r = np.radians(frm)
    return -spd * np.sin(r), -spd * np.cos(r)


def quiver_km(ax, X, Y, u, v, c=None, clim=(0, 12), cmap="viridis", km_per_ms=WIND_SCALE, color=None):
    kw = dict(angles="xy", scale_units="xy", scale=1 / km_per_ms, width=0.0032, headwidth=3.6,
              headlength=4.2, pivot="tail", zorder=4)
    if color is not None:
        return ax.quiver(X, Y, u, v, color=color, **kw)
    return ax.quiver(X, Y, u, v, c, cmap=cmap, clim=clim, **kw)


# ---------- 12. wind vectors at 10 m and hub height ----------
def wind_vectors_hub_height():
    g = np.arange(-240, 401, 55.0); gy = np.arange(-380, 821, 55.0)
    X, Y = np.meshgrid(g, gy)
    s10, frm = synoptic_wind(X, Y)
    alpha = 0.14  # power-law exponent: 4 m/s at 10 m -> 5.8 m/s at 150 m (wind-profile figure)
    s150 = s10 * (150 / 10) ** alpha
    fig, axes = plt.subplots(1, 2, figsize=(11, 6.4))
    for ax, s, title in [(axes[0], s10, f"10 m (surface layer S)\nmean {s10.mean():.1f} m/s"),
                         (axes[1], s150, f"150 m (hub height H)\nmean {s150.mean():.1f} m/s, ×{(150 / 10) ** alpha:.2f}")]:
        km_map(ax)
        u, v = to_uv(s, frm)
        q = quiver_km(ax, X, Y, u, v, s, clim=(6, 14))
        ax.set_title(title, fontsize=10)
    fig.colorbar(q, ax=axes, shrink=0.75, label="Wind speed, m/s", pad=0.02)
    fig.suptitle("The same weather at two heights: the wind is about 1.5× stronger at hub height",
                 fontsize=10, y=0.98)
    fig.text(0.5, 0.01, "Arrows point where the air moves. Power-law profile, α = 0.14 (illustrative). " + ILLUS,
             ha="center", fontsize=8, color="#555")
    save(fig, "wind-vectors-hub-height")


# ---------- 13. superobs: average components, never angles ----------
def superobs_components():
    frm = np.array([330, 345, 15, 30.0]); spd = np.array([5, 6, 5, 4.0])
    u, v = to_uv(spd, frm)
    mu, mv = u.mean(), v.mean()
    comp_speed, comp_dir = math.hypot(mu, mv), (math.degrees(math.atan2(-mu, -mv)) % 360)
    ang_dir = frm.mean() % 360; ang_speed = spd.mean()
    fig, ax = plt.subplots(figsize=(6.4, 6.4))
    ax.axhline(0, color=C["grid"], lw=1); ax.axvline(0, color=C["grid"], lw=1)
    for i in range(frm.size):
        ax.annotate("", xy=(u[i], v[i]), xytext=(0, 0), arrowprops=dict(arrowstyle="-|>", color=C["fg"], lw=1.2))
        ax.text(u[i] * 1.08, v[i] * 1.08, f"{frm[i]:.0f}°, {spd[i]:.0f} m/s", fontsize=7, color=C["fg"])
    ax.annotate("", xy=(mu, mv), xytext=(0, 0), arrowprops=dict(arrowstyle="-|>", color=C["act"], lw=3))
    ax.text(0.5, -2.2, f"Component mean (used):\nfrom {comp_dir:.0f}°, {comp_speed:.1f} m/s", fontsize=8, ha="left", color=C["act"])
    ang_u, ang_v = to_uv(np.array([ang_speed]), np.array([ang_dir]))
    ax.annotate("", xy=(ang_u[0], ang_v[0]), xytext=(0, 0), arrowprops=dict(arrowstyle="-|>", color=C["td"], lw=2, ls="--"))
    ax.text(ang_u[0] + 0.3, ang_v[0] + 0.5, f"Average of angles (wrong):\nfrom {ang_dir:.0f}°, {ang_speed:.1f} m/s", fontsize=8, color=C["td"])
    ax.set_xlim(-6.5, 6.5); ax.set_ylim(-7.2, 6.5); ax.set_aspect("equal")
    ax.set_xlabel("Eastward component, m/s"); ax.set_ylabel("Northward component, m/s")
    ax.set_title("Superobservation: four vectors in one 10 km cell")
    ax.text(-6.3, 6.1, "Blue: observed (label = wind from)", fontsize=8, color=C["fg"])
    fig.text(0.99, 0.01, "Numbers computed from the four observations. " + ILLUS, ha="right", fontsize=7, color="#777")
    save(fig, "superobs-components")


# ---------- 14. superposition: background + increment = analysis ----------
def truth_wind(x, y):
    """Synthetic truth: the model is 40 % too strong in a weak-wind zone west-central (illustrative)."""
    ub, vb = to_uv(*synoptic_wind(x, y))
    G = np.exp(-((x + 40) ** 2 + (y - 170) ** 2) / (2 * 110 ** 2))
    return ub * (1 - 0.4 * G), vb * (1 - 0.4 * G)


def superposition_over_finland():
    rng = np.random.default_rng(7)
    g = np.arange(-240, 401, 20.0); gy = np.arange(-380, 821, 20.0)
    X, Y = np.meshgrid(g, gy)
    ub, vb = to_uv(*synoptic_wind(X, Y))
    ut, vt = truth_wind(X, Y)
    # Observations exist only where clouds are: the western half (cloud vectors).
    ox = rng.uniform(-240, 90, 70); oy = rng.uniform(-380, 820, 70)
    obs_u_true, obs_v_true = truth_wind(ox, oy)
    obs_u = obs_u_true + rng.normal(0, 0.4, ox.size); obs_v = obs_v_true + rng.normal(0, 0.4, ox.size)
    bo_u, bo_v = to_uv(*synoptic_wind(ox, oy))
    innov_u, innov_v = obs_u - bo_u, obs_v - bo_v
    # Residual optimal interpolation (engine.md section 3): sigma_b 1.2 m/s, sigma_o 0.4 m/s, L 75 km.
    L, sb, so = 75.0, 1.2, 0.4
    dd = np.hypot(ox[:, None] - ox, oy[:, None] - oy)
    A = sb ** 2 * np.exp(-dd ** 2 / (2 * L ** 2)) + so ** 2 * np.eye(ox.size)
    dg = np.hypot(X.ravel()[:, None] - ox, Y.ravel()[:, None] - oy)
    K = sb ** 2 * np.exp(-dg ** 2 / (2 * L ** 2))
    iu = (K @ np.linalg.solve(A, innov_u)).reshape(X.shape)
    iv = (K @ np.linalg.solve(A, innov_v)).reshape(X.shape)
    ua, va = ub + iu, vb + iv

    west, east = X < 90, X > 200
    rmse = lambda u, v, m: float(np.sqrt(np.mean(((u - ut) ** 2 + (v - vt) ** 2)[m])))
    s = slice(None, None, 3)  # thin the arrows for display
    fig, axes = plt.subplots(1, 4, figsize=(17, 5.6))
    km_map(axes[0]); quiver_km(axes[0], X[s, s], Y[s, s], ub[s, s], vb[s, s], np.hypot(ub, vb)[s, s], clim=(5, 12))
    axes[0].set_title(f"1  Background (model)\nwest RMSE {rmse(ub, vb, west):.2f} m/s, east {rmse(ub, vb, east):.2f}", fontsize=9)

    km_map(axes[1]); axes[1].scatter(ox, oy, s=10, color=C["own"], zorder=5)
    quiver_km(axes[1], ox, oy, innov_u, innov_v, color=C["own"], km_per_ms=25)
    axes[1].set_title("2  Observations minus background\n(innovations at cloud vectors)", fontsize=9)

    km_map(axes[2])
    mag = np.hypot(iu, iv)
    pm = axes[2].pcolormesh(X, Y, mag, cmap="Oranges", vmin=0, vmax=max(mag.max(), 0.5), shading="auto", zorder=2, alpha=0.8)
    quiver_km(axes[2], X[s, s], Y[s, s], iu[s, s], iv[s, s], color=C["act"], km_per_ms=25)
    fig.colorbar(pm, ax=axes[2], shrink=0.6, label="|increment|, m/s", pad=0.02)
    axes[2].set_title("3  Increment: fades where no observation is", fontsize=9)

    km_map(axes[3]); quiver_km(axes[3], X[s, s], Y[s, s], ua[s, s], va[s, s], np.hypot(ua, va)[s, s], clim=(5, 12))
    axes[3].set_title(f"4  Analysis = 1 + 3\nwest RMSE {rmse(ua, va, west):.2f} m/s, east {rmse(ua, va, east):.2f}", fontsize=9)

    fig.suptitle("Superposition: the analysis is the model plus a correction that fades with distance from observations",
                 fontsize=10, y=1.0)
    fig.text(0.5, -0.01, "Orange dots: observations (western half only, where clouds are). Truth is synthetic. " + ILLUS,
             ha="center", fontsize=8, color="#555")
    save(fig, "superposition-over-finland")


# ---------- 15. satellite image analysis: block matching on two frames ----------
def flow_block_matching():
    rng = np.random.default_rng(3)
    nx, ny, px_km = 200, 150, 1.0  # 1 km pixels over a 200 × 150 km scene
    x = (np.arange(nx) + 0.5) * px_km; y = (np.arange(ny) + 0.5) * px_km
    X, Y = np.meshgrid(x, y)
    n = 70
    cx, cy = rng.uniform(0, 120, n), rng.uniform(0, ny, n)  # clouds only in the western 120 km; the east is clear sky
    sz, amp = rng.uniform(4, 10, n), rng.uniform(0.5, 1.0, n)
    U, V = 8.5, 8.5  # true motion, m/s: 12 m/s towards the north-east

    def frame(t_s, seed):
        sx, sy = U * t_s / 1000, V * t_s / 1000  # km moved since t = 0
        cloud = np.zeros_like(X)
        for i in range(n):
            cloud += amp[i] * np.exp(-((X - cx[i] - sx) ** 2 + (Y - cy[i] - sy) ** 2) / (2 * sz[i] ** 2))
        tb = 285 - 40 * np.clip(cloud, 0, 1)  # IR brightness temperature, K: cold cloud is low
        return tb + np.random.default_rng(seed).normal(0, 0.3, tb.shape)

    DT = 1200.0  # 20 min between frames
    I1, I2 = frame(0, 11), frame(DT, 12)
    B, R = 24, 16  # block size and search radius, pixels
    h = B // 2
    rows = []
    for by in range(h + R, ny - h - R, 12):
        for bx in range(h + R, nx - h - R, 12):
            ref = I1[by - h:by + h, bx - h:bx + h]
            ssd = np.empty((2 * R + 1, 2 * R + 1))
            for j, dy in enumerate(range(-R, R + 1)):
                for i, dxp in enumerate(range(-R, R + 1)):
                    tgt = I2[by - h + dy:by + h + dy, bx - h + dxp:bx + h + dxp]
                    ssd[j, i] = np.sum((ref - tgt) ** 2)
            j, i = np.unravel_index(np.argmin(ssd), ssd.shape)

            def parab(sm, s0, sp):  # sub-pixel offset of the minimum
                den = sm - 2 * s0 + sp
                return 0.5 * (sm - sp) / den if den > 0 else 0.0

            ox = parab(ssd[j, i - 1], ssd[j, i], ssd[j, i + 1]) if 0 < i < 2 * R else 0.0
            oy = parab(ssd[j - 1, i], ssd[j, i], ssd[j + 1, i]) if 0 < j < 2 * R else 0.0
            dxp, dyp = (i - R) + ox, (j - R) + oy  # pixels moved
            rows.append((bx, by, dxp, dyp, ref.std()))
    rows = np.array(rows)
    texture = rows[:, 4]
    ok = texture >= 1.5  # flat blocks give no reliable motion (confidence threshold, assumption)
    err = np.hypot(rows[ok, 2] * px_km * 1000 / DT - U, rows[ok, 3] * px_km * 1000 / DT - V)
    rms = float(np.sqrt(np.mean(err ** 2)))

    fig, axes = plt.subplots(1, 3, figsize=(16, 5.6))
    ext = (0, nx * px_km, 0, ny * px_km)
    for ax, img, title in [(axes[0], I1, "Frame at 12:00 (IR 10.8 µm)"), (axes[1], I2, "Frame at 12:20")]:
        im = ax.imshow(img, origin="lower", extent=ext, cmap="gray_r", vmin=245, vmax=285)
        ax.set_title(title, fontsize=10); ax.set_xticks([]); ax.set_yticks([])
    fig.colorbar(im, ax=axes[:2], shrink=0.8, label="Brightness temperature, K (white = cold cloud)", pad=0.02)
    ax = axes[2]
    ax.imshow(I1, origin="lower", extent=ext, cmap="gray_r", vmin=245, vmax=285, alpha=0.6)
    bx, by = rows[:, 0] * px_km, rows[:, 1] * px_km
    ax.quiver(bx[ok], by[ok], rows[ok, 2] * px_km, rows[ok, 3] * px_km, angles="xy", scale_units="xy", scale=1,
              color=C["td"], width=0.004, zorder=4)
    ax.plot(bx[~ok], by[~ok], "x", color="#555", ms=5, zorder=4)
    ax.set_title(f"Estimated motion over frame 1: {ok.sum()} blocks accepted\n"
                 f"RMS error {rms:.2f} m/s (true speed {math.hypot(U, V):.0f} m/s)", fontsize=10)
    ax.set_xticks([]); ax.set_yticks([]); ax.set_xlim(ext[0], ext[1]); ax.set_ylim(ext[2], ext[3])
    fig.suptitle("Satellite motion: two frames 20 min apart, matched block by block (flat blocks, ×, are rejected)",
                 fontsize=10, y=1.0)
    fig.text(0.5, -0.02, "Synthetic cloud scene moved by a known wind; each arrow is the displacement found for one 24 × 24 km block. " + ILLUS,
             ha="center", fontsize=8, color="#555")
    save(fig, "flow-block-matching")


def showcase_top_days():
    """Bar chart of the five costliest Helsinki days (from vahti report --showcase fg-da)."""
    metrics = HERE.parent.parent.parent / "reports" / "showcase_fg_da_metrics.json"
    if not metrics.is_file():
        print("skip showcase_top_days (run: vahti report --showcase fg-da)")
        return
    data = json.loads(metrics.read_text())
    days = data.get("top_days") or []
    if not days:
        print("skip showcase_top_days (empty top_days)")
        return
    labels = [d["day_helsinki"] for d in days]
    costs = [d["cost_eur"] / 1e6 for d in days]
    fig, ax = plt.subplots(figsize=(7.2, 4))
    ax.barh(labels[::-1], costs[::-1], color=C["fg"])
    ax.set_xlabel("Imbalance cost, M€ (FG-DA, national, hypothetical)")
    ax.set_title("Five most expensive days (stored Finnish prices and production)")
    fig.text(
        0.5,
        -0.06,
        f"Intraday spread {data.get('spread_eur_per_mwh', 5)} €/MWh; "
        f"aFRR energy from {data.get('markers', {}).get('afrr_energy', '2024-06-12')}; "
        f"mFRR activation from {data.get('markers', {}).get('mfrr_energy', '2025-03-04')}.",
        ha="center",
        fontsize=8,
        color="#555",
    )
    save(fig, "showcase-top-days")


def showcase_monthly():
    """Monthly FG-DA MAE and cost (from vahti report --showcase fg-da)."""
    metrics = HERE.parent.parent.parent / "reports" / "showcase_fg_da_metrics.json"
    if not metrics.is_file():
        print("skip showcase_monthly (run: vahti report --showcase fg-da)")
        return
    data = json.loads(metrics.read_text())
    rows = data.get("monthly") or []
    if not rows:
        print("skip showcase_monthly (empty monthly)")
        return
    months = [r["month"] for r in rows]
    mae = [r["mae_mw"] for r in rows]
    cost = [r["cost_eur"] / 1e6 for r in rows]
    x = np.arange(len(months))
    fig, ax1 = plt.subplots(figsize=(10, 4.2))
    ax1.bar(x, mae, color=C["fg"], alpha=0.85, label="MAE (MW)")
    ax1.set_ylabel("MAE (MW)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(months, rotation=45, ha="right")
    ax2 = ax1.twinx()
    ax2.plot(x, cost, color=C["td"], marker="o", label="Cost (M€)")
    ax2.set_ylabel("Imbalance cost (M€)")
    for date_s, label in (("2024-06", "aFRR"), ("2025-03", "mFRR")):
        if date_s in months:
            ax1.axvline(months.index(date_s), color="#888", ls="--", lw=1)
            ax1.text(months.index(date_s), ax1.get_ylim()[1] * 0.95, label, fontsize=8, color="#555")
    ax1.set_title("FG-DA error and imbalance cost by month (Helsinki)")
    fig.tight_layout()
    save(fig, "showcase-monthly")


FIGURES = [information_freshness, lead_time_concept, region_map, viewing_zenith_map, asof_snapshots, settlement_example,
           nwp_availability, anticyclone_comparison, weights_vs_distance, kalman_example, optical_flow_window,
           wind_profile, power_curve, nowcast_deviation, rolling_origin, bootstrap_by_day,
           wind_vectors_hub_height, superobs_components, superposition_over_finland, flow_block_matching,
           showcase_top_days, showcase_monthly]

if __name__ == "__main__":
    import sys
    wanted = set(sys.argv[1:])  # optional: names of figure functions to regenerate only
    for f in FIGURES:
        if not wanted or f.__name__ in wanted:
            f()
