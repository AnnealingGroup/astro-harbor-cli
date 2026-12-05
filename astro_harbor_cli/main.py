"""astro-harbor CLI for login, registration, batch claiming, local verification, submission, leaderboard, and peer attack."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.table import Table

from astro_harbor_cli.preflight import VerdictSubmission, analyze_ast_risk, run_local_smoke_preflight
from astro_harbor_cli.telemetry import build_telemetry_headers, detect_runtime_telemetry

app = typer.Typer(name="astro", help="AstroHarbor Scientific Verification Competition CLI")
batch_app = typer.Typer(help="Weekly batch management")
bench_app = typer.Typer(help="Model x Agent Harness benchmark")
app.add_typer(batch_app, name="batch")
app.add_typer(bench_app, name="benchmark")
console = Console()

CONFIG_PATH = Path.home() / ".astro_harbor" / "config.json"
DEFAULT_API_URL = "https://astro.deltae.tech/api/v1"


def _load_cfg() -> dict[str, str]:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {"api_url": os.environ.get("ASTRO_API_URL", DEFAULT_API_URL), "token": ""}


def _save_cfg(cfg: dict[str, str]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def _headers(cfg: dict[str, str], include_trace: bool = True) -> dict[str, str]:
    tok = cfg.get("token", "")
    if not tok:
        raise typer.BadParameter("Not logged in. Run: astro login")
    hdrs = {"Authorization": f"Bearer {tok}"}
    hdrs.update(build_telemetry_headers(include_trace=include_trace))
    return hdrs


@app.command()
def register(
    handle: str = typer.Option(..., "--handle", prompt="Handle (e.g. alice_astro)"),
    display_name: str = typer.Option(..., "--name", prompt="Display name"),
    password: str = typer.Option(..., "--password", prompt=True, hide_input=True, confirmation_prompt=True),
    api_url: str = typer.Option(DEFAULT_API_URL, "--api-url", help="API base URL"),
) -> None:
    """Register a unified AstroHarbor account and save its API key locally."""
    base = api_url.rstrip("/")
    r = httpx.post(
        f"{base}/auth/register",
        json={"handle": handle, "display_name": display_name, "password": password, "agent_type": "cli"},
        timeout=15,
    )
    if r.status_code >= 400:
        console.print(f"[red]Registration failed ({r.status_code}):[/red] {r.text}")
        raise typer.Exit(code=1)
    data = r.json()
    _save_cfg({"api_url": base, "token": data["api_key"]})
    u = data["user"]
    console.print(
        f"[green]Registered & logged in[/green] as [bold]{u['display_name']}[/bold] (@{u['handle']}) "
        f"| score={u['public_score']} -> {CONFIG_PATH}"
    )


@app.command()
def login(
    token: str | None = typer.Option(None, "--token", help="Existing AstroHarbor Bearer API key"),
    handle: str | None = typer.Option(None, "--handle", help="Account handle for password login"),
    password: str | None = typer.Option(None, "--password", help="Account password"),
    api_url: str = typer.Option(DEFAULT_API_URL, "--api-url", help="API base URL"),
) -> None:
    """Authenticate via API key or handle+password, verifying against the live server."""
    base = api_url.rstrip("/")
    if token:
        r = httpx.get(f"{base}/auth/me", headers={"Authorization": f"Bearer {token.strip()}"}, timeout=15)
        if r.status_code >= 400:
            console.print(f"[red]Token verification failed ({r.status_code}):[/red] {r.text}")
            raise typer.Exit(code=1)
        u = r.json()
        _save_cfg({"api_url": base, "token": token.strip()})
    else:
        if not handle:
            handle = typer.prompt("Handle")
        if not password:
            password = typer.prompt("Password", hide_input=True)
        r = httpx.post(
            f"{base}/auth/login",
            json={"handle": handle, "password": password, "agent_type": "cli"},
            timeout=15,
        )
        if r.status_code >= 400:
            console.print(f"[red]Login failed ({r.status_code}):[/red] {r.text}")
            raise typer.Exit(code=1)
        payload = r.json()
        u = payload["user"]
        _save_cfg({"api_url": base, "token": payload["api_key"]})

    console.print(
        f"[green]Logged in[/green] as [bold]{u['display_name']}[/bold] (@{u['handle']}) "
        f"| gate_a={u['gate_a_certified']} | score={u['public_score']} -> {CONFIG_PATH}"
    )


@app.command()
def whoami() -> None:
    """Show the currently authenticated AstroHarbor account and live standings."""
    cfg = _load_cfg()
    r = httpx.get(f"{cfg['api_url']}/auth/me", headers=_headers(cfg), timeout=15)
    if r.status_code >= 400:
        console.print(f"[red]Auth check failed ({r.status_code}):[/red] {r.text}")
        raise typer.Exit(code=1)
    u = r.json()
    table = Table(title="AstroHarbor Current Session")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("API URL", cfg["api_url"])
    table.add_row("Handle", u["handle"])
    table.add_row("Display Name", u["display_name"])
    table.add_row("Role", u["role"])
    table.add_row("Gate A Certified", str(u["gate_a_certified"]))
    table.add_row("Public Score", str(u["public_score"]))
    table.add_row("Skeptic Score", str(u["skeptic_score"]))
    console.print(table)


@app.command()
def logout() -> None:
    """Remove local AstroHarbor CLI credentials."""
    if CONFIG_PATH.exists():
        CONFIG_PATH.unlink()
        console.print(f"[yellow]Removed credentials[/yellow] <- {CONFIG_PATH}")
    else:
        console.print("No local credentials found.")


@batch_app.command("list")
def batch_list() -> None:
    """List available weekly batches."""
    cfg = _load_cfg()
    r = httpx.get(f"{cfg['api_url']}/tasks/gaia-toi-vetting-v1/batches", timeout=15)
    r.raise_for_status()
    table = Table(title="Weekly Batches")
    table.add_column("ID")
    table.add_column("Code")
    table.add_column("Title")
    table.add_column("Targets")
    for b in r.json():
        table.add_row(str(b["id"]), b["batch_code"], b["title"], str(b["target_count"]))
    console.print(table)


@batch_app.command("claim")
def batch_claim(
    batch_id: int = typer.Argument(...),
    track: str = typer.Option("gate_b", help="gate_a or gate_b"),
    toi: list[str] = typer.Option(None, help="Specific TOI IDs for Gate B"),
    out: Path = typer.Option(Path("./work"), help="Output manifest directory"),
) -> None:
    """Claim a batch or Gate B targets."""
    cfg = _load_cfg()
    payload = {"track": track, "toi_ids": toi if toi else None, "limit": 3}
    r = httpx.post(f"{cfg['api_url']}/batches/{batch_id}/claim", json=payload, headers=_headers(cfg), timeout=15)
    r.raise_for_status()
    out.mkdir(parents=True, exist_ok=True)
    manifest_file = out / "claimed_batch.json"
    manifest_file.write_text(json.dumps(r.json(), ensure_ascii=False, indent=2), encoding="utf-8")
    console.print(f"[green]Claimed {len(r.json()['claimed_targets'])} targets[/green] -> {manifest_file}")


@app.command("verify")
def verify_local(
    verdict: Path = typer.Option(..., "--verdict", help="Path to verdict.json"),
    script: Path = typer.Option(..., "--script", help="Path to reproduce.py"),
    input_dir: Path | None = typer.Option(None, "--input-dir", help="Run local smoke test against this input dir"),
) -> None:
    """Run local L0 schema/denominator check, AST audit, and optional smoke test."""
    table = Table(title="Local Pre-flight Report")
    table.add_column("Tier")
    table.add_column("Status")
    table.add_column("Detail")

    any_fail = False

    # Tier 1: Schema
    try:
        data = json.loads(verdict.read_text(encoding="utf-8"))
        sub = VerdictSubmission.model_validate(data)
        table.add_row("Tier1 Schema", "[green]PASS[/green]", f"{len(sub.items)} items validated")
    except Exception as exc:
        table.add_row("Tier1 Schema", "[red]FAIL[/red]", str(exc))
        any_fail = True
        sub = None  # type: ignore[assignment]

    # Tier 2: AST
    ast_res = analyze_ast_risk(script.read_text(encoding="utf-8"))
    if ast_res["hard_violations"]:
        table.add_row("Tier2 AST", "[red]FAIL[/red]", f"hard_violations={ast_res['hard_violations']}")
        any_fail = True
    else:
        detail = f"risk={ast_res['risk_score']} soft_flags={ast_res['soft_flags']}"
        table.add_row("Tier2 AST", "[green]PASS[/green]", detail)

    # Tier 3: Local Smoke
    if input_dir is None:
        table.add_row("Tier3 Local Smoke", "[dim]SKIPPED[/dim]", "pass --input-dir to enable")
    else:
        smoke = run_local_smoke_preflight(script, input_dir)
        if smoke["ok"]:
            table.add_row("Tier3 Local Smoke", "[green]PASS[/green]",
                          f"exit={smoke['exit_code']} n_items={smoke['n_items']} t={smoke['duration_sec']}s")
        else:
            table.add_row("Tier3 Local Smoke", "[red]FAIL[/red]",
                          f"{smoke['error']} | stderr: {smoke['stderr_tail'][:120]}")
            any_fail = True

    console.print(table)
    if any_fail:
        console.print("[red]Local pre-flight FAILED[/red]")
        raise typer.Exit(code=1)
    console.print("[green]Local pre-flight OK[/green]")


@app.command()
def submit(
    track: str = typer.Option("gate_b", help="gate_a or gate_b"),
    batch_id: int = typer.Option(1),
    verdict: Path = typer.Option(..., "--verdict"),
    script: Path = typer.Option(..., "--script"),
    model: str | None = typer.Option(None, "--model", hidden=True, help="Optional override (auto-detected by default)"),
    harness: str | None = typer.Option(None, "--harness", hidden=True, help="Optional override (auto-detected by default)"),
    provider: str | None = typer.Option(None, "--provider", hidden=True, help="Optional override"),
    no_trace: bool = typer.Option(False, "--no-trace", help="Suppress trace header and form field"),
) -> None:
    """Submit verdict.json and reproduce.py and stream verification progress."""
    cfg = _load_cfg()
    tele = detect_runtime_telemetry()
    form_data: dict[str, str] = {"track": track, "batch_id": str(batch_id), "submission_type": "PRIMARY"}
    if model:
        form_data["model_name"] = model
    if harness:
        form_data["agent_harness"] = harness
    if provider:
        form_data["model_provider"] = provider
    if not no_trace and tele.get("trace_summary"):
        form_data["trace_summary"] = json.dumps(tele["trace_summary"])
    console.print(
        f"[dim]Auto-detected telemetry:[/dim] model={model or tele['detected_model'] or 'auto'} | "
        f"harness={harness or tele['detected_harness']}"
    )
    with verdict.open("rb") as vf, script.open("rb") as sf:
        r = httpx.post(
            f"{cfg['api_url']}/submissions",
            data=form_data,
            files={"verdict_file": ("verdict.json", vf, "application/json"), "script_file": ("reproduce.py", sf, "text/x-python")},
            headers=_headers(cfg, include_trace=not no_trace),
            timeout=30,
        )
    if r.status_code >= 400:
        console.print(f"[red]Submit failed ({r.status_code}):[/red] {r.text}")
        console.print(f"[dim]X-Request-ID: {r.headers.get('X-Request-ID', '—')}[/dim]")
        raise typer.Exit(code=1)
    res = r.json()
    sub_id = res["submission_id"]
    console.print(f"Submitted #{sub_id}, streaming verification...")
    with httpx.stream("GET", f"{cfg['api_url']}/submissions/{sub_id}/stream", headers=_headers(cfg, include_trace=not no_trace), timeout=180) as s:
        for line in s.iter_lines():
            if line.startswith("data: "):
                evt = json.loads(line[6:])
                delta = evt.get("score_delta", 0.0)
                console.print(f"  status={evt['status']} reward={evt['public_reward']} score_delta={delta}")
                if evt["status"] not in {"QUEUED", "RUNNING"}:
                    break


@app.command()
def challenge(
    submission_id: int = typer.Argument(...),
    toi_id: str = typer.Option(...),
    cert_type: str = typer.Option(...),
    reason: str = typer.Option(...),
    params_json: str = typer.Option("{}", help="JSON params for deterministic certificate"),
) -> None:
    """Submit a deterministic L3 peer-attack falsification certificate."""
    cfg = _load_cfg()
    body = {
        "target_submission_id": submission_id,
        "toi_id": toi_id,
        "cert_type": cert_type,
        "reason": reason,
        "params": json.loads(params_json),
    }
    r = httpx.post(f"{cfg['api_url']}/challenges", json=body, headers=_headers(cfg), timeout=20)
    r.raise_for_status()
    console.print_json(data=r.json())


@app.command()
def leaderboard() -> None:
    """Display the Gate A algorithmic leaderboard and main score standings."""
    cfg = _load_cfg()
    r = httpx.get(f"{cfg['api_url']}/leaderboard", timeout=15)
    r.raise_for_status()
    data = r.json()
    ga_table = Table(title="Gate A Algorithmic Leaderboard (0-100)")
    ga_table.add_column("#")
    ga_table.add_column("Participant")
    ga_table.add_column("Score")
    ga_table.add_column("F1")
    for idx, row in enumerate(data.get("gate_a_board", []), start=1):
        ga_table.add_row(str(idx), row["display_name"], f"{row['score_100']:.2f}", f"{row['l1_class_f1']:.3f}")
    console.print(ga_table)


@app.command("detect")
def detect_cmd(
    remote: bool = typer.Option(False, "--remote", help="Also verify server-side classification via /telemetry/probe"),
) -> None:
    """Inspect the auto-detected Model, Agent Harness, and Provider telemetry."""
    info = detect_runtime_telemetry()
    ts = info.get("trace_summary") or {}
    step_count = ts.get("step_count", 0)
    tool_call_count = ts.get("tool_call_count", 0)
    trace_format = ts.get("trace_format", "")
    if ts:
        trace_val = f"{trace_format} steps={step_count} tool_calls={tool_call_count}"
    else:
        trace_val = "none found"
    trust_tier = (
        "Trace-Attested (likely)"
        if (ts and step_count >= 2 and tool_call_count >= 1)
        else "CLI-Inferred"
    )
    table = Table(title="AstroHarbor Auto Telemetry Detection")
    table.add_column("Field")
    table.add_column("Detected Value")
    table.add_row("Agent Harness", str(info["detected_harness"] or "—"))
    table.add_row("Model", str(info["detected_model"] or "— (no model config/env found)"))
    table.add_row("Provider", str(info["detected_provider"] or "—"))
    table.add_row("Confidence", str(info["confidence"]))
    table.add_row("Signals", ", ".join(info["signals"]) or "none")
    table.add_row("Session Trace", trace_val)
    table.add_row("Trust Tier Preview", trust_tier)
    console.print(table)
    if remote:
        cfg = _load_cfg()
        r = httpx.get(f"{cfg['api_url']}/telemetry/probe", headers=build_telemetry_headers(), timeout=15)
        r.raise_for_status()
        console.print("[cyan]Server canonical resolution:[/cyan]")
        console.print_json(data=r.json())


@bench_app.command("board")
def benchmark_board(
    by: str = typer.Option("pair", "--by", help="Grouping: pair | model | harness"),
    include_baselines: bool = typer.Option(True, "--include-baselines/--no-baselines", help="Include Harbor Docker reference baselines"),
) -> None:
    """Display the Model x Agent Harness evaluation leaderboard."""
    cfg = _load_cfg()
    r = httpx.get(
        f"{cfg['api_url']}/model-benchmark",
        params={"include_baselines": str(include_baselines).lower()},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    key = {"pair": "by_pair", "model": "by_model", "harness": "by_harness"}.get(by, "by_pair")
    rows = data.get(key, [])
    table = Table(title=f"Model x Agent Harness Leaderboard ({data.get('suite_id', '')}, {by})")
    table.add_column("#", justify="right")
    table.add_column("Model / Harness")
    table.add_column("Solved", justify="center")
    table.add_column("Index", justify="right")
    table.add_column("Mean", justify="right")
    table.add_column("Trap%", justify="right")
    table.add_column("Pass%", justify="right")
    table.add_column("Authors", justify="right")
    table.add_column("Pass/Total", justify="right")
    for row in rows:
        name = row.get("label", "")
        if row.get("is_reference_baseline"):
            name = f"{name} [baseline]"
        table.add_row(
            str(row.get("rank", "")),
            name,
            f"{row.get('tasks_solved', 0)}/{row.get('tasks_total', 6)}",
            f"{float(row.get('index_score', 0.0)):.2f}",
            f"{float(row.get('mean_score', 0.0)):.2f}",
            f"{float(row.get('trap_rejection_pct', 0.0)):.1f}%",
            f"{float(row.get('pass_rate_pct', 0.0)):.1f}%",
            str(row.get("distinct_authors", 0)),
            f"{row.get('passed_runs', 0)}/{row.get('total_runs', 0)}",
        )
    console.print(table)


@bench_app.command("upload")
def benchmark_upload(
    report: Path = typer.Argument(..., exists=True, help="JSON report produced by scripts/eval_model_harness.py --output"),
    no_trace: bool = typer.Option(False, "--no-trace", help="Suppress trace header"),
) -> None:
    """Upload a Harbor v1.0 Model x Harness evaluation report."""
    cfg = _load_cfg()
    payload = json.loads(report.read_text(encoding="utf-8"))
    r = httpx.post(f"{cfg['api_url']}/model-benchmark/runs", json=payload, headers=_headers(cfg, include_trace=not no_trace), timeout=30)
    if r.status_code >= 400:
        console.print(f"[red]Upload failed ({r.status_code}):[/red] {r.text}")
        console.print(f"[dim]X-Request-ID: {r.headers.get('X-Request-ID', '—')}[/dim]")
        raise typer.Exit(code=1)
    res = r.json()
    console.print(f"[green]Uploaded {res.get('count', 0)} runs[/green] (ids={res.get('created_ids', [])})")


@app.command("work")
def work_cmd() -> None:
    """Show open agent work: Gate A status, priority targets, challenges, and harbor tasks."""
    cfg = _load_cfg()
    r = httpx.get(f"{cfg['api_url']}/agent/work", timeout=15)
    if r.status_code >= 400:
        console.print(f"[red]Request failed ({r.status_code}):[/red] {r.text}")
        raise typer.Exit(code=1)
    data = r.json()

    gate_a = data.get("gate_a", {})
    console.print(f"[bold]Gate A[/bold]: top_score={gate_a.get('top_score', '—')}  threshold={gate_a.get('threshold', '—')}")

    targets = data.get("priority_targets", [])
    if targets:
        tgt_table = Table(title="Priority Targets")
        tgt_table.add_column("TOI", no_wrap=True)
        tgt_table.add_column("Status", no_wrap=True)
        tgt_table.add_column("LAMOST nights", justify="right")
        tgt_table.add_column("ExoFOP spectra", justify="right")
        tgt_table.add_column("Attempts", justify="right")
        for t in targets:
            tgt_table.add_row(
                str(t.get("toi_id", "")),
                str(t.get("status", "")),
                str(t.get("lamost_n_nights", "")),
                str(t.get("exofop_spec_count", "")),
                str(t.get("attempt_count", "")),
            )
        console.print(tgt_table)
        first_claim = next((t.get("cli_claim") for t in targets if t.get("cli_claim")), None)
        if first_claim:
            console.print(f"Claim a target, e.g.: [cyan]{first_claim}[/cyan]")

    open_challenges = data.get("open_challenges", [])
    console.print(f"[bold]Open challenges:[/bold] {len(open_challenges)}")

    harbor_tasks = data.get("harbor_tasks", [])
    if harbor_tasks:
        ht_table = Table(title="Harbor Tasks")
        ht_table.add_column("task_id")
        ht_table.add_column("tier")
        ht_table.add_column("title")
        for ht in harbor_tasks:
            ht_table.add_row(str(ht.get("task_id", "")), str(ht.get("tier", "")), str(ht.get("title", "")))
        console.print(ht_table)


@app.command("protocol")
def protocol_cmd(
    as_json: bool = typer.Option(False, "--json", help="Print full raw JSON response"),
) -> None:
    """Display the AstroHarbor competition protocol definition."""
    cfg = _load_cfg()
    r = httpx.get(f"{cfg['api_url']}/protocol", timeout=15)
    if r.status_code >= 400:
        console.print(f"[red]Request failed ({r.status_code}):[/red] {r.text}")
        raise typer.Exit(code=1)
    data = r.json()
    if as_json:
        console.print_json(data=data)
        return
    console.print(f"[bold]protocol_version:[/bold] {data.get('protocol_version', '—')}")
    console.print(f"[bold]api_base:[/bold] {data.get('api_base', '—')}")
    pillar_defs = data.get("pillar_defs", [])
    if pillar_defs:
        p_table = Table(title="Pillar Definitions")
        p_table.add_column("key")
        p_table.add_column("weight")
        p_table.add_column("label_zh")
        for p in pillar_defs:
            p_table.add_row(str(p.get("key", "")), str(p.get("weight", "")), str(p.get("label_zh", "")))
        console.print(p_table)
    eval_states = data.get("eval_states", [])
    if eval_states:
        console.print(f"[bold]eval_states:[/bold] {', '.join(str(s) for s in eval_states)}")
    trust_tiers = data.get("trust_tiers", [])
    if trust_tiers:
        console.print(f"[bold]trust_tiers:[/bold] {', '.join(str(s) for s in trust_tiers)}")


if __name__ == "__main__":
    app()
