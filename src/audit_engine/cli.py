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
def generate(
    out: Annotated[Path, typer.Option(help="Output folder")] = Path("data/synthetic/run"),
    seed: Annotated[int, typer.Option(help="Random seed")] = 42,
    scale: Annotated[float, typer.Option(help="1.0 gives about 50,000 vouchers")] = 1.0,
    anomaly_rate: Annotated[float, typer.Option(help="Share of vouchers to corrupt")] = 0.025,
    config_dir: Annotated[Path | None, typer.Option(help="Folder with YAML overrides")] = None,
) -> None:
    """Generate a synthetic ledger with labelled anomalies and ERP-style exports."""
    # Imported lazily so `check-config` starts fast.
    from audit_engine.synthetic import generate_ledger, write_ledger  # noqa: PLC0415

    cfg = load_config(config_dir)
    ledger = generate_ledger(cfg, seed=seed, scale=scale, anomaly_rate=anomaly_rate)
    paths = write_ledger(ledger, out, seed=seed)
    m = ledger.manifest
    typer.echo(
        f"{m['vouchers']:,} vouchers, {m['lines']:,} lines, {m['parties']:,} parties; "
        f"{m['anomaly_vouchers']:,} anomalous and "
        f"{m['legit_edge_vouchers']:,} legit edge-case vouchers"
    )
    typer.echo(f"Written to {paths['manifest'].parent}")


@app.command("check-config")
def check_config(
    config_dir: Annotated[Path | None, typer.Option(help="Folder with YAML overrides")] = None,
) -> None:
    """Load and validate configuration, then print a short summary."""
    cfg = load_config(config_dir)
    typer.echo(f"Company: {cfg.audit.company.name} ({cfg.audit.company.gstin})")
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
