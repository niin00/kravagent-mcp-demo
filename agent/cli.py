"""Kommandolinje: run, status, inspect, reset.

    python -m agent run            # hent forfalte, foreslå, godkjenn, overlever
    python -m agent status         # følg krav hos inkassopartner
    python -m agent inspect        # vis verktøyene serveren tilbyr (første steg mot ekte server)
    python -m agent reset          # nullstill mock-serverens tilstand
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import tomllib
from dataclasses import dataclass, fields
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from .audit import AuditLog
from .claims import ClaimsToolError, ServerConfig, connect
from .explain import AnthropicLLM, explain
from .ledger import build_snapshots, load_ledger
from .policy import Action, Recommendation, Thresholds, nok, recommend

ROOT = Path(__file__).resolve().parent.parent
console = Console()

STYLE = {
    Action.HANDOVER: "bold red",
    Action.FINAL_REMINDER: "yellow",
    Action.CALL_CUSTOMER: "bold yellow",
    Action.PAYMENT_PLAN: "yellow",
    Action.HOLD_DISPUTE: "magenta",
    Action.WAIT_FOR_PROMISE: "cyan",
    Action.REMINDER: "green",
    Action.TIGHTEN_TERMS: "blue",
    Action.FOLLOW_CLAIM: "dim",
    Action.NO_ACTION: "dim",
}


# -- konfig ------------------------------------------------------------------
@dataclass
class Config:
    ledger: Path
    today: date | None
    server: ServerConfig
    thresholds: Thresholds


def load_config(path: Path | None) -> Config:
    path = path or (ROOT / "config.toml" if (ROOT / "config.toml").exists() else ROOT / "config.example.toml")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    src = raw.get("source", {})
    srv = dict(raw.get("server", {}))
    tools = raw.get("tools")
    server = ServerConfig(**{k: v for k, v in srv.items() if k in {f.name for f in fields(ServerConfig)}})
    if tools:
        server.tools = {**server.tools, **tools}
    th_keys = {f.name for f in fields(Thresholds)}
    th = Thresholds(**{k: v for k, v in raw.get("thresholds", {}).items() if k in th_keys})
    today = src.get("today")
    return Config(
        ledger=(ROOT / src.get("ledger", "data/ledger.json")),
        today=date.fromisoformat(today) if isinstance(today, str) else today,
        server=server,
        thresholds=th,
    )


# -- godkjenning ---------------------------------------------------------------
Decision = str  # "approve" | "reject" | "skip"
Approver = Callable[[Recommendation], Decision]


def interactive_approver(rec: Recommendation) -> Decision:
    choices = {"g": "approve", "a": "reject", "h": "skip"}
    keys = r"\[g]odkjenn / \[a]vvis / \[h]opp over"
    prompt = f"[bold red]Overlever til inkasso?[/] {keys}" if rec.is_write else f"Legg i oppgavelisten? {keys}"
    ans = Prompt.ask(prompt, choices=list(choices), default="h", show_choices=False)
    return choices[ans]


def scripted_approver(approve: set[str]) -> Approver:
    return lambda rec: "approve" if rec.customer_id in approve else "skip"


# -- visning -------------------------------------------------------------------
def render_overview(recs: list[Recommendation], snaps_by_id: dict) -> None:
    t = Table(title="Én anbefaling per kunde", title_justify="left", expand=False)
    t.add_column("Kunde")
    t.add_column("Forfalt", justify="right")
    t.add_column("Eldste", justify="right")
    t.add_column("Anbefalt handling")
    t.add_column("Godkj.", justify="center")
    for r in recs:
        s = snaps_by_id[r.customer_id]
        t.add_row(
            r.customer_name,
            nok(s.overdue_total) if s.overdue else "–",
            f"{s.max_days_overdue} d" if s.overdue else "–",
            Text(r.label, style=STYLE[r.action]),
            "MCP" if r.is_write else ("ja" if r.requires_approval else ""),
        )
    console.print(t)


def render_card(rec: Recommendation, i: int, n: int, source: str) -> None:
    body = Text()
    body.append(f"{rec.label}\n", style=STYLE[rec.action])
    body.append("\nHvorfor\n", style="bold")
    for e in rec.evidence:
        body.append(f"  • {e}\n")
    if rec.alternatives:
        body.append("\nVurdert og valgt bort\n", style="bold")
        for a, w in rec.alternatives:
            body.append(f"  – {a}: ", style="dim")
            body.append(f"{w}\n")
    if source == "llm":  # malteksten gjentar bare bevisene over, så den vises ikke her
        body.append("\nForklaring ", style="bold")
        body.append("(Claude, kontrollert mot bevisene)\n", style="dim")
        body.append(f"  {rec.explanation}\n")
    elif source != "mal":
        body.append(f"\nForklaring: {source}\n", style="dim")
    body.append("\nNeste steg\n", style="bold")
    body.append(f"  {rec.next_step}")
    border = "red" if rec.is_write else "white"
    console.print(Panel(body, title=f"[{i}/{n}] {rec.customer_name}", border_style=border, expand=False, width=min(100, console.width)))


def render_payload_preview(rec: Recommendation, snap) -> None:
    c = snap.customer
    console.print("  [bold]Dette sendes til inkassopartner:[/]")
    for inv in rec.targets:
        console.print(
            f"    {inv.invoice_no}  {nok(inv.amount):>12}  forfalt {inv.due_date:%d.%m.%Y}  "
            f"→ {c.name} (org.nr {c.org_no})"
        )


# -- kommandoer ----------------------------------------------------------------
def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


async def cmd_run(cfg: Config, args: argparse.Namespace, approver: Approver | None = None) -> dict:
    meta, customers, invoices = load_ledger(cfg.ledger)
    today = cfg.today or date.fromisoformat(meta["as_of"])
    runs_root = Path(os.environ.get("AGENT_RUNS_DIR", ROOT / "runs"))
    run_dir = runs_root / datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 2
    while run_dir.exists():
        run_dir = runs_root / f"{datetime.now():%Y%m%d-%H%M%S}-{n}"
        n += 1
    audit = AuditLog(run_dir)
    audit.event("run_started", ledger=str(cfg.ledger), today=today, dry_run=args.dry_run,
                creditor=meta.get("creditor"), transport=cfg.server.transport)

    console.rule(f"[bold]Kravagent[/] · {meta.get('creditor', {}).get('name', '')} · {today:%d.%m.%Y}")

    # Fase 1: kun lesing. Hent eksisterende krav så vi aldri overleverer samme faktura to ganger.
    async with connect(cfg.server) as gw:
        tools = await gw.list_tools()
        existing = await gw.list_claims()
        audit.event("tool_calls", phase="read", calls=gw.calls)
    console.print(
        f"Koblet til kravserver via MCP ({cfg.server.transport}) · verktøy: "
        f"{', '.join(t.name for t in tools)} · {len(existing)} krav fra før"
    )

    snaps = build_snapshots(customers, invoices, today, existing)
    snaps_by_id = {s.customer.customer_id: s for s in snaps}
    n_overdue = sum(len(s.overdue) for s in snaps)
    console.print(f"Leste {len(invoices)} fakturaer for {len(customers)} kunder · {n_overdue} forfalte som ikke er overlevert\n")

    llm = None
    if args.llm:
        if os.environ.get("ANTHROPIC_API_KEY"):
            llm = AnthropicLLM()
        else:
            console.print("[yellow]--llm brukt, men ANTHROPIC_API_KEY er ikke satt. Bruker mal.[/]")

    recs: list[Recommendation] = []
    sources: dict[str, str] = {}
    for s in snaps:
        r = recommend(s, cfg.thresholds)
        ex = explain(r, llm)
        r.explanation, sources[r.customer_id] = ex.text, ex.source
        recs.append(r)
        audit.event("recommendation", customer_id=r.customer_id, customer=r.customer_name,
                    action=r.action, evidence=r.evidence, alternatives=r.alternatives,
                    targets=[i.invoice_no for i in r.targets], explanation=r.explanation,
                    explanation_source=ex.source)

    render_overview(recs, snaps_by_id)

    # Fase 2: menneskelig godkjenning. Ingen åpen skrivetilkobling mens noen tenker.
    approver = approver or (scripted_approver(set(args.approve or [])) if args.non_interactive else interactive_approver)
    pending = [r for r in recs if r.requires_approval]
    decisions: dict[str, Decision] = {}
    for i, r in enumerate(pending, 1):
        console.print()
        render_card(r, i, len(pending), sources[r.customer_id])
        if r.is_write:
            render_payload_preview(r, snaps_by_id[r.customer_id])
        d = approver(r)
        decisions[r.customer_id] = d
        audit.event("decision", customer_id=r.customer_id, action=r.action, decision=d,
                    decided_by="menneske (interaktiv)" if approver is interactive_approver else "skript")
        mark = {"approve": "[green]✓ godkjent[/]", "reject": "[red]✗ avvist[/]", "skip": "[dim]– hoppet over[/]"}[d]
        console.print(f"  {mark}")

    tasks = [r for r in pending if decisions.get(r.customer_id) == "approve" and not r.is_write]
    handovers = [r for r in pending if decisions.get(r.customer_id) == "approve" and r.is_write]

    if tasks:
        lines = [f"# Oppgaver {today:%d.%m.%Y}\n"]
        for r in tasks:
            lines.append(f"- [ ] **{r.customer_name}** – {r.label}. {r.next_step}\n  - {r.explanation}")
        (run_dir / "oppgaver.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Fase 3: skriv – bare det som er godkjent.
    created: list[dict] = []
    if handovers and args.dry_run:
        console.print("\n[yellow]--dry-run: ingen krav opprettet.[/]")
    elif handovers:
        console.rule("Overlevering til inkassopartner")
        async with connect(cfg.server) as gw:
            for r in handovers:
                s = snaps_by_id[r.customer_id]
                for inv in r.targets:
                    try:
                        res = await gw.create_claim(inv, s.customer, meta.get("creditor", {}))
                        st = await gw.get_claim_status(res["claim_id"])
                        created.append(st)
                        dup = " (fantes fra før – ikke duplisert)" if res.get("duplicate") else ""
                        console.print(
                            f"  [green]✓[/] {inv.invoice_no} → krav [bold]{res['claim_id']}[/] · "
                            f"status: {st['status']}{dup}"
                        )
                    except ClaimsToolError as e:
                        console.print(f"  [red]✗ {inv.invoice_no}: {e}[/]")
            audit.event("tool_calls", phase="write", calls=gw.calls)

    summary = {
        "run_dir": str(_rel(run_dir)),
        "recommendations": {r.customer_id: r.action.value for r in recs},
        "decisions": decisions,
        "claims_created": [c["claim_id"] for c in created],
        "tasks": [r.customer_id for r in tasks],
    }
    audit.event("run_finished", **summary)
    console.print()
    console.rule()
    console.print(
        f"{len(created)} krav opprettet · {len(tasks)} oppgaver til deg"
        + (f" ([bold]{_rel(run_dir)}/oppgaver.md[/])" if tasks else "")
        + f" · revisjonslogg: {_rel(run_dir)}/audit.jsonl"
    )
    return summary


async def cmd_status(cfg: Config, args: argparse.Namespace) -> list[dict]:
    async with connect(cfg.server) as gw:
        claims = await gw.list_claims()
        details = [await gw.get_claim_status(c["claim_id"]) for c in claims]
    t = Table(title="Krav hos inkassopartner", title_justify="left")
    t.add_column("Krav", no_wrap=True)
    t.add_column("Faktura", no_wrap=True)
    t.add_column("Skyldner")
    t.add_column("Hovedstol", justify="right", no_wrap=True)
    t.add_column("Status")
    for d in details:
        last = d.get("timeline", [{}])[-1]
        t.add_row(d["claim_id"], d["creditor_reference"], d["debtor_name"], nok(d["principal_amount"]),
                  last.get("description", d["status"]))
    console.print(t if details else "Ingen krav.")
    return details


async def cmd_inspect(cfg: Config, args: argparse.Namespace) -> None:
    async with connect(cfg.server) as gw:
        tools = await gw.list_tools()
    for tool in tools:
        console.print(Panel(
            json.dumps(tool.input_schema, ensure_ascii=False, indent=2),
            title=f"{tool.name}", subtitle=(tool.description or "")[:90], expand=False,
        ))
    mapped = set(cfg.server.tools.values())
    missing = mapped - {t.name for t in tools}
    if missing:
        console.print(f"[red]Verktøy i config som serveren ikke har: {', '.join(sorted(missing))}[/] "
                      "– oppdater [tools] i config.toml.")
    else:
        console.print("[green]Alle tre verktøyene i config finnes på serveren.[/]")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m agent", description="Kravagent-demo mot MCP-kravserver")
    p.add_argument("--config", type=Path, help="Sti til config.toml")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Hent forfalte, foreslå én handling per kunde, godkjenn, overlever")
    r.add_argument("--dry-run", action="store_true", help="Ikke opprett krav, selv om de godkjennes")
    r.add_argument("--llm", action="store_true", help="La Claude formulere forklaringene (krever ANTHROPIC_API_KEY)")
    r.add_argument("--non-interactive", action="store_true", help="Ingen spørsmål; bare --approve godkjennes")
    r.add_argument("--approve", type=lambda s: [x.strip() for x in s.split(",") if x.strip()],
                   help="Kunde-IDer som godkjennes i --non-interactive, f.eks. C03,C08")
    sub.add_parser("status", help="Vis status for krav hos inkassopartner")
    sub.add_parser("inspect", help="List verktøy og skjema fra serveren")
    sub.add_parser("reset", help="Slett mock-serverens tilstand og tidligere kjøringer")
    args = p.parse_args(argv)
    cfg = load_config(args.config)

    if args.cmd == "run":
        asyncio.run(cmd_run(cfg, args))
    elif args.cmd == "status":
        asyncio.run(cmd_status(cfg, args))
    elif args.cmd == "inspect":
        asyncio.run(cmd_inspect(cfg, args))
    elif args.cmd == "reset":
        for d in (ROOT / ".mock_state", ROOT / "runs"):
            shutil.rmtree(d, ignore_errors=True)
        console.print("Nullstilt.")
