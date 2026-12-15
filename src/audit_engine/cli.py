"""Command-line entry point: ``audit-engine <command>``.

The thinnest possible wrapper; all logic lives in the package.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from audit_engine.config import load_config

app = typer.Typer(
    help="Financial audit, anomaly detection and GST compliance engine.", no_args_is_help=True
)


@app.command()
def generate(  # noqa: PLR0917
    out: Annotated[Path, typer.Option(help="Output folder")] = Path("data/synthetic/run"),
    seed: Annotated[int, typer.Option(help="Random seed")] = 42,
    scale: Annotated[float, typer.Option(help="1.0 gives about 50,000 vouchers")] = 1.0,
    anomaly_rate: Annotated[float, typer.Option(help="Share of vouchers to corrupt")] = 0.025,
    clients: Annotated[
        int, typer.Option(help="Demo clients (1-3); more than one writes a sub-folder each")
    ] = 1,
    config_dir: Annotated[Path | None, typer.Option(help="Folder with YAML overrides")] = None,
) -> None:
    """Generate synthetic ledgers with labelled anomalies and ERP-style exports."""
    # Imported lazily so `check-config` starts fast.
    from audit_engine.synthetic import write_ledger  # noqa: PLC0415
    from audit_engine.synthetic.portfolio import generate_portfolio  # noqa: PLC0415

    cfg = load_config(config_dir)
    for ledger in generate_portfolio(
        cfg, clients, seed=seed, scale=scale, anomaly_rate=anomaly_rate
    ):
        target = out / ledger.client.client_id if clients > 1 else out
        paths = write_ledger(ledger, target, seed=seed)
        m = ledger.manifest
        typer.echo(
            f"{ledger.client.client_id} {ledger.client.name}: {m['vouchers']:,} vouchers, "
            f"{m['lines']:,} lines, {m['parties']:,} parties; {m['anomaly_vouchers']:,} "
            "anomalous and "
            f"{m['legit_edge_vouchers']:,} legit edge-case vouchers -> {paths['manifest'].parent}"
        )


@app.command()
def audit(
    data: Annotated[
        Path, typer.Argument(help="Client folder with client.json and canonical/ or erp/")
    ],
    source: Annotated[
        str, typer.Option(help="canonical (Parquet) or tally (Tally XML export)")
    ] = "canonical",
    out: Annotated[
        Path | None, typer.Option(help="Where to write flags (default <data>/audit)")
    ] = None,
    config_dir: Annotated[Path | None, typer.Option(help="Folder with YAML overrides")] = None,
) -> None:
    """Run ingestion, preparation and all detectors for one client folder."""
    from audit_engine.workflow import audit_folder  # noqa: PLC0415

    cfg = load_config(config_dir)
    report = audit_folder(cfg, data, source=source, out=out)
    for line in report.summary_lines():
        typer.echo(line)


@app.command("check-config")
def check_config(
    config_dir: Annotated[Path | None, typer.Option(help="Folder with YAML overrides")] = None,
) -> None:
    """Load and validate configuration, then print a short summary."""
    cfg = load_config(config_dir)
    typer.echo(
        "Approval limits: "
        + ", ".join(
            f"{x.role} < {x.max_inr if x.max_inr is not None else 'unlimited'}"
            for x in cfg.audit.approval_limits
        )
    )
    for s in cfg.gst.rate_schedules:
        rates = ", ".join(str(r) for r in s.standard_rates)
        typer.echo(f"{s.name}: {s.effective_from} to {s.effective_to or 'now'}: {rates}")
    typer.echo(f"ERP profiles: {', '.join(cfg.erp.profiles)}")


if __name__ == "__main__":
    app()
