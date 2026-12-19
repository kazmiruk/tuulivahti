"""Command-line entry point `vahti`.

Purpose: one place that wires the subcommands (`init`, `backfill`, `update`, `quality`,
`attribution`, `settle`, `report`) as they are implemented milestone by milestone.
Inputs: command-line arguments; credentials from the environment or `.env`.
Outputs: exit code and console output; subcommands write to the data store and `reports/`.
Explained in: docs/architecture.md (CLI) and openspec/changes/m0-markets-core/tasks.md.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer

from tuulivahti import __version__
from tuulivahti.config import (
    load_clusters_config,
    load_ingest_config,
    load_registry_config,
    load_settle_config,
    read_env,
    resolve_paths,
)
from tuulivahti.data.catalog import CatalogError, load_catalog
from tuulivahti.data.events import EventStore
from tuulivahti.data.project import init_project
from tuulivahti.data.store import Store
from tuulivahti.logging_setup import configure_logging
from tuulivahti.ops import (
    EXIT_USAGE,
    RunReport,
    UpdateState,
    run_backfill,
    run_update,
)
from tuulivahti.registry import build_registry_snapshot
from tuulivahti.report.attribution import render_attribution, sources_in_store
from tuulivahti.report.quality import build_report, render_markdown
from tuulivahti.settle import SettleError, parse_portfolio, render_summary, run_settlement
from tuulivahti.sources.checkpoint import Checkpoints
from tuulivahti.sources.registry import LICENCES, build_plugins

app = typer.Typer(
    name="vahti",
    help="Tuulivahti: wind nowcasting and imbalance early warning for Finland.",
    no_args_is_help=True,
    add_completion=False,
)

registry_app = typer.Typer(help="Wind fleet registry (M1).", no_args_is_help=True)
ecmwf_app = typer.Typer(help="ECMWF open-data grid snapshots (M1).", no_args_is_help=True)
fci_app = typer.Typer(help="MTG FCI L1c tailor crops (M2).", no_args_is_help=True)
app.add_typer(registry_app, name="registry")
app.add_typer(ecmwf_app, name="ecmwf")
app.add_typer(fci_app, name="fci")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"vahti {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Tuulivahti command-line interface."""


@app.command()
def catalog(
    path: Annotated[
        Path,
        typer.Option("--path", help="Catalogue file to validate and list."),
    ] = Path("config/catalog.yaml"),
) -> None:
    """Validate the series catalogue and list its entries; exit 1 naming any faulty entry."""
    try:
        loaded = load_catalog(path)
    except CatalogError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    for entry in loaded:
        flags = ",".join(f for f in ("forecast", "snapshot", "not_as_of") if getattr(entry, f))
        typer.echo(
            f"{entry.key:<24} {entry.source}:{entry.source_id:<8} {entry.unit:<6} "
            f"{entry.resolution_s:>5}s  {flags}"
        )
    typer.echo(f"{len(loaded)} series OK")


@app.command()
def init(
    path: Annotated[
        Path,
        typer.Option(
            "--path",
            help="Project root in which to create config/, data/, cache/, reports/, .env.example.",
        ),
    ] = Path("."),
) -> None:
    """Create the directory layout and `.env.example`; existing files are never overwritten."""
    result = init_project(path)
    for item in result.created:
        typer.echo(f"created   {item}")
    for item in result.existing:
        typer.echo(f"exists    {item}")
    if any(p.name == ".env.example" for p in result.created):
        typer.echo("Next: cp .env.example .env and fill in your keys (never commit .env).")


PathOption = Annotated[
    Path, typer.Option("--path", help="Project root (holds config/, data/, .env).")
]
KeysOption = Annotated[
    list[str] | None, typer.Option("--key", help="Only this series key; repeat for several.")
]


def _open_project(root: Path):
    """Load config, catalogue, store and plugins; exit with code 2 on a bad configuration."""
    paths = resolve_paths(root)
    env = read_env(paths.root)
    configure_logging(env)
    try:
        catalog = load_catalog(paths.config_dir / "catalog.yaml")
    except CatalogError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    state_dir = paths.data_dir / "state"
    store = Store(paths.data_dir, catalog)
    return (
        paths,
        catalog,
        store,
        EventStore(paths.data_dir, catalog),
        build_plugins(catalog, env, state_dir, paths),
    )


def _finish(report: RunReport) -> None:
    for source, reason in sorted(report.unavailable.items()):
        typer.echo(f"source {source} unavailable: {reason}", err=True)
    for line in report.lines():
        typer.echo(line)
    raise typer.Exit(code=report.exit_code)


@app.command()
def update(
    path: PathOption = Path("."),
    key: KeysOption = None,
    force: Annotated[bool, typer.Option("--force", help="Ignore per-series cadence.")] = False,
) -> None:
    """Fetch new data for every due series and take snapshots; safe to run every 5 minutes."""
    paths, catalog, store, event_store, plugins = _open_project(path)
    try:
        report = run_update(
            catalog,
            store,
            event_store,
            plugins,
            UpdateState(paths.data_dir / "state" / "update.json"),
            load_ingest_config(paths.config_dir / "ingest.yaml"),
            now=datetime.now(UTC),
            keys=key,
            force=force,
        )
    except KeyError as exc:
        typer.echo(str(exc.args[0]), err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    _finish(report)


@app.command()
def backfill(
    from_: Annotated[str, typer.Option("--from", help="First day to fetch, YYYY-MM-DD (UTC).")],
    to: Annotated[
        str | None, typer.Option("--to", help="Stop before this day, YYYY-MM-DD (default: now).")
    ] = None,
    path: PathOption = Path("."),
    key: KeysOption = None,
    restart: Annotated[
        bool, typer.Option("--restart", help="Ignore saved checkpoints and start again.")
    ] = False,
) -> None:
    """Fetch history in daily chunks; resumes from checkpoints and stops at 95 % of the budget."""
    try:
        start = date.fromisoformat(from_)
        end = date.fromisoformat(to) if to else None
    except ValueError:
        typer.echo("dates must look like 2024-01-01", err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    paths, catalog, store, event_store, plugins = _open_project(path)
    try:
        report = run_backfill(
            catalog,
            store,
            event_store,
            plugins,
            Checkpoints(paths.data_dir / "state" / "checkpoints"),
            start=start,
            end=end,
            now=datetime.now(UTC),
            keys=key,
            restart=restart,
        )
    except KeyError as exc:
        typer.echo(str(exc.args[0]), err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    _finish(report)


@registry_app.command("build")
def registry_build(
    path: PathOption = Path("."),
    ev_file: Annotated[
        Path | None,
        typer.Option("--ev-file", help="Local Energiavirasto XLSX (default: download)."),
    ] = None,
    uu_file: Annotated[
        Path | None,
        typer.Option("--uu-file", help="Local Suomen Uusiutuvat XLSX (default: download)."),
    ] = None,
) -> None:
    """Fetch registry spreadsheets and write a snapshot under data/registry/."""
    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_registry_config(paths.config_dir / "registry.yaml")
    clusters_cfg = load_clusters_config(paths.config_dir / "clusters.yaml")
    ev_bytes = ev_file.read_bytes() if ev_file else None
    uu_bytes = uu_file.read_bytes() if uu_file else None
    registry_dir = paths.data_dir / "registry"
    result = build_registry_snapshot(
        registry_dir,
        cfg,
        clusters_cfg,
        store=store,
        ev_bytes=ev_bytes,
        uu_bytes=uu_bytes,
    )
    cov = (
        f", Fingrid coverage {result.fingrid_coverage_pct:.1f}%"
        if result.fingrid_coverage_pct is not None
        else ""
    )
    typer.echo(
        f"wrote {result.output_path}: {result.parks_rows} parks "
        f"({result.matched} matched, {result.geocoded} geocoded){cov}; "
        f"map {result.map_path}"
    )


@ecmwf_app.command("poll")
def ecmwf_poll(path: PathOption = Path(".")) -> None:
    """Incremental ECMWF crop + cluster points; safe on a 10-minute VM timer."""
    from tuulivahti.config import load_ecmwf_config, load_ecmwf_grid_config
    from tuulivahti.sources.ecmwf import EcmwfClient, ecmwf_limiter
    from tuulivahti.sources.ecmwf_grid import GridCollector, GridStore

    paths, catalog, store, _event_store, _plugins = _open_project(path)
    surface = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    grid_cfg = load_ecmwf_grid_config(paths.config_dir / "ecmwf_grid.yaml")
    now = datetime.now(UTC)
    client = EcmwfClient(surface, ecmwf_limiter(paths.data_dir / "state", surface))
    collector = GridCollector(
        surface,
        grid_cfg,
        client,
        GridStore(paths.cache_dir / "ecmwf_grid"),
        catalog,
        store,
    )
    result = collector.poll(now)
    state = UpdateState(paths.data_dir / "state" / "update.json")
    for entry in catalog:
        if entry.source == "ecmwf" and entry.key.startswith("ecmwf_"):
            state.mark(entry.key, now)
    typer.echo(
        f"ecmwf poll: runs {result.runs_complete} complete, "
        f"{result.runs_incomplete} incomplete; "
        f"points inserted {result.points_inserted}; "
        f"grid cache {result.cache_bytes / 1e6:.0f} MB"
        + (f"; pruned {result.pruned_bytes / 1e6:.1f} MB" if result.pruned_bytes else "")
    )


@fci_app.command("fetch")
def fci_fetch(
    path: PathOption = Path("."),
    prune: Annotated[
        bool,
        typer.Option("--prune", help="Remove crops older than retention_days after fetch."),
    ] = True,
) -> None:
    """Download the latest FCI L1c tailor crop (long-running; run on VM timer)."""
    import eumdac

    from tuulivahti.config import load_fci_config
    from tuulivahti.data.fci_store import FciCropStore
    from tuulivahti.sources.fci_tailor import download_tailor_crop

    paths, _catalog, _store, _event_store, _plugins = _open_project(path)
    cfg = load_fci_config(paths.config_dir / "fci.yaml")
    env = read_env(paths.root / ".env")
    token = eumdac.AccessToken((env["EUMETSAT_KEY"], env["EUMETSAT_SECRET"]))
    crop_store = FciCropStore(paths.data_dir, cfg)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = crop_store.crops_dir / f"fci_{stamp}.nc"
    result = download_tailor_crop(token=token, cfg=cfg, dest=dest)
    crop_store.register(result)
    removed = crop_store.prune() if prune else 0
    typer.echo(
        f"wrote {result.path} ({result.download_bytes / 1e6:.1f} MB, "
        f"sensing={result.sensing_start_utc}); pruned {removed} file(s)"
    )


@app.command()
def quality(
    path: PathOption = Path("."),
    output: Annotated[
        Path | None, typer.Option("--output", help="Report file (default: reports/quality.md).")
    ] = None,
) -> None:
    """Write the data-quality report: coverage, gaps, duplicates, snapshot cadence, value ranges."""
    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_ingest_config(paths.config_dir / "ingest.yaml")
    report = build_report(store, cfg)
    target = output or paths.reports_dir / "quality.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding="utf-8")
    flagged = sum(
        1 for s in report.series if s.gap_count or s.snapshot_gap_count or s.possibly_retired
    )
    typer.echo(
        f"wrote {target}: {len(report.series)} series, {flagged} with gaps or flags, "
        f"{len(report.empty_keys)} catalogue series without data"
    )


@app.command()
def attribution(
    path: PathOption = Path("."),
    output: Annotated[
        Path | None, typer.Option("--output", help="Output file (default: ATTRIBUTION.md).")
    ] = None,
) -> None:
    """Write ATTRIBUTION.md listing every source and licence present in the local store."""
    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    uses = sources_in_store(store)
    target = output or paths.root / "ATTRIBUTION.md"
    target.write_text(render_attribution(uses, LICENCES), encoding="utf-8")
    typer.echo(f"wrote {target}: {len(uses)} source(s)")


@app.command()
def report(
    path: PathOption = Path("."),
    showcase: Annotated[
        str | None,
        typer.Option("--showcase", help="Static showcase report (M0): fg-da."),
    ] = None,
    from_: Annotated[
        str | None,
        typer.Option("--from", help="First day YYYY-MM-DD UTC (default 2024-01-01)."),
    ] = None,
    to: Annotated[
        str | None,
        typer.Option("--to", help="Stop before this day UTC (default: tomorrow)."),
    ] = None,
    spread: Annotated[
        float | None,
        typer.Option(help="Intraday spread €/MWh (default from config/settle.yaml)."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="HTML path (default: reports/showcase_fg_da.html)."),
    ] = None,
) -> None:
    """Write static HTML reports (M0 showcase: FG-DA error and cost)."""
    from tuulivahti.config import load_settle_config
    from tuulivahti.report.showcase import build_showcase, render_html, write_figure_metrics

    if showcase != "fg-da":
        typer.echo("use --showcase fg-da", err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_settle_config(paths.config_dir / "settle.yaml")
    now = datetime.now(UTC)
    start = _day(from_) if from_ else datetime(2024, 1, 1, tzinfo=UTC)
    end = (
        _day(to)
        if to
        else (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    result = build_showcase(store, cfg, start=start, end=end, spread=spread)
    html = render_html(result)
    target = output or paths.reports_dir / "showcase_fg_da.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    metrics = paths.reports_dir / "showcase_fg_da_metrics.json"
    write_figure_metrics(result, metrics)
    typer.echo(
        f"wrote {target} and {metrics} "
        f"({result.intervals_kept} intervals, top day "
        f"{result.top_days['day_helsinki'][0] if result.top_days.height else '—'})"
    )


@app.command()
def settle(
    from_: Annotated[str, typer.Option("--from", help="First day, YYYY-MM-DD (UTC).")],
    to: Annotated[str, typer.Option("--to", help="Stop before this day, YYYY-MM-DD (UTC).")],
    path: PathOption = Path("."),
    variants: Annotated[
        str | None,
        typer.Option(
            "--variants",
            help="Comma-separated variants from config/settle.yaml (default: all). "
            "The first one is the baseline of 'saving %'.",
        ),
    ] = None,
    portfolio: Annotated[
        str, typer.Option("--portfolio", help="'national' (default) or 'park:<MW>'.")
    ] = "national",
    spread: Annotated[
        float | None, typer.Option("--spread", help="Intraday spread, EUR/MWh (default: config).")
    ] = None,
    lead_minutes: Annotated[
        int | None,
        typer.Option("--lead-minutes", help="Minimum lead of a correction (default: config)."),
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", help="Also write the summary as CSV.")
    ] = None,
) -> None:
    """Settle forecast variants on real prices: imbalance volume, cost and share of the saving."""
    try:
        start = datetime.combine(date.fromisoformat(from_), datetime.min.time(), UTC)
        end = datetime.combine(date.fromisoformat(to), datetime.min.time(), UTC)
    except ValueError:
        typer.echo("dates must look like 2025-01-01", err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_settle_config(paths.config_dir / "settle.yaml")
    names = (
        [v.strip() for v in variants.split(",") if v.strip()] if variants else list(cfg.variants)
    )
    try:
        result = run_settlement(
            store,
            cfg,
            start=start,
            end=end,
            variants=names,
            portfolio=parse_portfolio(portfolio),
            spread=spread,
            lead_minutes=lead_minutes,
        )
    except SettleError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=EXIT_USAGE) from None
    typer.echo(render_summary(result))
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        result.summary.write_csv(output)
        typer.echo(f"wrote {output}")


@app.command()
def nowcast(
    path: PathOption = Path("."),
    replay: Annotated[
        bool,
        typer.Option("--replay", help="Recompute every cycle since the archive start (minutes)."),
    ] = False,
    no_store: Annotated[
        bool, typer.Option("--no-store", help="Do not write the median series to the store.")
    ] = False,
) -> None:
    """Hub-wind nowcast TV-KF: replay the archive, or compute the cycles since the last one."""
    from tuulivahti.config import load_ecmwf_config, load_nowcast_config
    from tuulivahti.engine.job import live_job, replay_job

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_nowcast_config(paths.config_dir / "nowcast.yaml")
    ecmwf = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    now = datetime.now(UTC)
    directory = paths.data_dir / "nowcast"
    job = replay_job if replay else live_job
    summary = job(store, directory, cfg, ecmwf, now=now, write_store=not no_store)
    typer.echo(
        f"cycles={summary.cycles} rows={summary.rows} fits={summary.months_fitted} {summary.note}"
    )


@app.command()
def blend(
    path: PathOption = Path("."),
    replay: Annotated[
        bool,
        typer.Option("--replay", help="Score every replay cycle with rolling weights."),
    ] = False,
    evaluate: Annotated[
        bool,
        typer.Option(
            "--evaluate",
            help="Compare the combination with the open forecasts per lead; writes "
            "reports/blend_evaluation.md (needs the stored replay blend).",
        ),
    ] = False,
    evaluate_live: Annotated[
        bool,
        typer.Option(
            "--evaluate-live",
            help="MAE per lead on live blend rows only (replay=false); writes "
            "reports/blend_live_evaluation.md.",
        ),
    ] = False,
) -> None:
    """Horizon combination per lead (M7): replay, the newest issue month, or the evaluation."""
    from tuulivahti.config import load_blend_config
    from tuulivahti.engine import source_eval
    from tuulivahti.engine.blend_job import _inputs, evaluation_euro, live_blend, replay_blend

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_blend_config(paths.config_dir / "blend.yaml")
    directory = paths.data_dir / "nowcast"
    if evaluate:
        import polars as pl

        settle_cfg = load_settle_config(paths.config_dir / "settle.yaml")
        euro = evaluation_euro(store, cfg, settle_cfg)
        inputs = _inputs(store, directory, cfg)
        if "replay" in inputs.columns:
            inputs = inputs.filter(pl.col("replay"))
        table, ablation = source_eval.compare(inputs, cfg, euro)
        rec = source_eval.recommendation(table)
        out = paths.root / "reports" / "blend_evaluation.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(source_eval.render(table, ablation, rec))
        from tuulivahti.engine.blend_job import write_evaluation

        write_evaluation(directory, table, ablation, rec)
        typer.echo(f"wrote {out} and the evaluation tables in {directory / 'blend'}")
        return
    if evaluate_live:
        import polars as pl

        from tuulivahti.engine.blend_job import write_live_evaluation

        path = directory / "blend" / "forecasts.parquet"
        if not path.is_file():
            typer.echo("run `vahti blend` on the VM or locally first", err=True)
            raise typer.Exit(code=EXIT_USAGE) from None
        live = pl.read_parquet(path)
        table = source_eval.live_table(live)
        label = "live" if not table.is_empty() else "no live rows yet"
        out = paths.root / "reports" / "blend_live_evaluation.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(source_eval.render_live(table, live_label=label))
        write_live_evaluation(directory, table)
        typer.echo(f"wrote {out} ({table.height} leads with data)")
        return
    summary = replay_blend(store, directory, cfg) if replay else live_blend(store, directory, cfg)
    typer.echo(
        f"rows={summary['rows']} fits={summary['fits']} available_fits={summary['available_fits']}"
    )


@app.command()
def imbalance(
    path: PathOption = Path("."),
    evaluate: Annotated[
        bool,
        typer.Option(
            "--evaluate",
            help="Replay-only spread-sign models and virtual-battery policies; "
            "writes reports/imbalance_direction.md.",
        ),
    ] = False,
) -> None:
    """M8 research: imbalance direction and battery backtest (not live trading)."""
    if not evaluate:
        typer.echo("use --evaluate", err=True)
        raise typer.Exit(code=EXIT_USAGE)
    from tuulivahti.config import load_imbalance_config
    from tuulivahti.engine.imbalance_direction import run_evaluate

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_imbalance_config(paths.config_dir / "imbalance.yaml")
    settle_cfg = load_settle_config(paths.config_dir / "settle.yaml")
    _metrics, _battery, report = run_evaluate(store, paths.data_dir, cfg, settle_cfg)
    out = paths.root / "reports" / "imbalance_direction.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    typer.echo(f"wrote {out}")


@app.command()
def benchmark(
    path: PathOption = Path("."),
    evaluate: Annotated[
        bool,
        typer.Option(
            "--evaluate",
            help="Fingrid benchmark (FG-DA/FG-RT/PERS/TV-KF); writes reports/fingrid_benchmark.md.",
        ),
    ] = False,
    html: Annotated[
        bool,
        typer.Option("--html", help="Also write reports/fingrid_benchmark.html."),
    ] = False,
) -> None:
    """M5: benchmark against Fingrid (preliminary until ≥3 live months)."""
    if not evaluate:
        typer.echo("use --evaluate", err=True)
        raise typer.Exit(code=EXIT_USAGE)
    from tuulivahti.config import load_benchmark_config, load_imbalance_config
    from tuulivahti.engine.fingrid_benchmark import run_evaluate
    from tuulivahti.report import benchmark_html

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    cfg = load_benchmark_config(paths.config_dir / "benchmark.yaml")
    settle_cfg = load_settle_config(paths.config_dir / "settle.yaml")
    imb_cfg = load_imbalance_config(paths.config_dir / "imbalance.yaml")
    meta, report = run_evaluate(store, paths.data_dir, cfg, settle_cfg, imb_cfg)
    out = paths.root / "reports" / "fingrid_benchmark.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    tag = "preliminary" if meta["preliminary"] else "ok"
    typer.echo(
        f"wrote {out} ({tag}, ramps={meta['ramp_events']}, live_months={meta['live_months']})"
    )
    if html:
        html_out = paths.root / "reports" / "fingrid_benchmark.html"
        html_out.write_text(
            benchmark_html.render(
                preliminary=meta["preliminary"],
                live_months=meta["live_months"],
                ramp_count=meta["ramp_events"],
                accuracy_rows=meta["accuracy_rows"],
                euro_rows=meta["euro_rows"],
                skill_ci_rows=meta["skill_ci_rows"],
            ),
            encoding="utf-8",
        )
        typer.echo(f"wrote {html_out}")


@app.command()
def serve(
    path: PathOption = Path("."),
    host: Annotated[
        str, typer.Option(help="Interface to listen on; only loopback addresses are accepted.")
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="TCP port.")] = 8765,
) -> None:
    """Serve the local demo (API under /api/v1, UI at /) on the loopback interface."""
    import uvicorn

    from tuulivahti.api.app import LOOPBACK_HOSTS, create_app

    if host not in LOOPBACK_HOSTS:
        typer.echo(
            f"refusing to listen on {host}: the demo has no authentication and is local only",
            err=True,
        )
        raise typer.Exit(code=EXIT_USAGE)
    paths = resolve_paths(path)
    configure_logging(read_env(paths.root))
    uvicorn.run(create_app(paths), host=host, port=port, log_level="info")


def _day(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        typer.echo(f"not a date (YYYY-MM-DD): {text}", err=True)
        raise typer.Exit(code=EXIT_USAGE) from None


@app.command()
def levels(
    path: PathOption = Path("."),
    start: Annotated[
        str | None, typer.Option("--from", help="First day, YYYY-MM-DD (UTC); default: 2 days ago.")
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="Stop before this day (default: now).")
    ] = None,
) -> None:
    """Fetch ECMWF pressure-level winds (regional crop) for the satellite departures."""
    from tuulivahti.config import load_ecmwf_config, load_levels_config
    from tuulivahti.sources.ecmwf import EcmwfClient, ecmwf_limiter
    from tuulivahti.sources.ecmwf_levels import LevelCollector, LevelStore

    paths = resolve_paths(path)
    configure_logging(read_env(paths.root))
    surface = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    cfg = load_levels_config(paths.config_dir / "levels.yaml")
    now = datetime.now(UTC)
    first = (
        _day(start)
        if start
        else (now - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    last = _day(end) if end else now
    client = EcmwfClient(surface, ecmwf_limiter(paths.data_dir / "state", surface))
    collector = LevelCollector(client, cfg, LevelStore(paths.cache_dir / "ecmwf_levels"))
    complete, incomplete = collector.collect(first, last, now)
    typer.echo(f"runs complete={complete} incomplete={incomplete}")


@app.command()
def departures(
    path: PathOption = Path("."),
    start: Annotated[
        str | None, typer.Option("--from", help="First day, YYYY-MM-DD (UTC); default: 2 days ago.")
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="Stop before this day (default: now).")
    ] = None,
) -> None:
    """Compute AMV departures from ECMWF per slot, box and layer and store the series."""
    from tuulivahti.config import load_amv_config, load_levels_config
    from tuulivahti.data.vectors import VectorStore
    from tuulivahti.engine.departures import run_departures
    from tuulivahti.sources.ecmwf_levels import LevelStore

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    now = datetime.now(UTC)
    first = (
        _day(start)
        if start
        else (now - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    last = _day(end) if end else now
    result = run_departures(
        store,
        VectorStore(paths.data_dir / "amv"),
        LevelStore(paths.cache_dir / "ecmwf_levels"),
        load_amv_config(paths.config_dir / "amv.yaml"),
        load_levels_config(paths.config_dir / "levels.yaml"),
        start=first,
        end=last,
        now=now,
    )
    typer.echo(f"slots={result.slots} without_model_run={result.no_run} rows={result.rows}")


@app.command()
def coverage(
    path: PathOption = Path("."),
    start: Annotated[
        str | None,
        typer.Option("--from", help="First day, YYYY-MM-DD (UTC); default: 30 days ago."),
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="Stop before this day (default: now).")
    ] = None,
) -> None:
    """Satellite coverage gate: share of slots with enough wind vectors; writes amv_gate.json."""
    from tuulivahti.config import load_amv_config
    from tuulivahti.engine.amv_gate import run_gate

    paths, _catalog, store, _event_store, _plugins = _open_project(path)
    now = datetime.now(UTC)
    first = (
        _day(start)
        if start
        else (now - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    last = _day(end) if end else now
    con = store.connect()
    try:
        result = run_gate(
            con,
            load_amv_config(paths.config_dir / "amv.yaml"),
            start=first,
            end=last,
            out=paths.data_dir / "nowcast" / "amv_gate.json",
        )
    finally:
        con.close()
    decision = result["decision"]
    typer.echo(
        f"slots stored={result['stored_slots']} missing={result['missing_slots']} "
        f"covered share={decision['share']} day={decision['share_day']} "
        f"other={decision['share_other']} go={result['go']}"
    )
    typer.echo(result["rule"])
