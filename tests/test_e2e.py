"""Ende-til-ende: ekte MCP over stdio mot mock-serveren som underprosess."""

import argparse
import asyncio
from pathlib import Path

import pytest

from agent.claims import connect
from agent.cli import cmd_run, load_config

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_RUNS_DIR", str(tmp_path / "runs"))
    c = load_config(ROOT / "config.example.toml")
    c.server.env = {"MOCK_STATE_PATH": str(tmp_path / "state" / "claims.json"), "MOCK_DAYS_PER_SECOND": "0"}
    return c


def args(**kw):
    return argparse.Namespace(dry_run=kw.get("dry_run", False), llm=False, non_interactive=True, approve=[])


def run(cfg, approver, **kw):
    return asyncio.run(cmd_run(cfg, args(**kw), approver=approver))


def claims(cfg):
    async def go():
        async with connect(cfg.server) as gw:
            return await gw.list_claims()

    return asyncio.run(go())


class Recorder:
    def __init__(self, decide):
        self.decide, self.seen = decide, []

    def __call__(self, rec):
        self.seen.append(rec.customer_id)
        return self.decide(rec)


def test_only_approved_handover_is_created(cfg):
    approver = Recorder(lambda r: "approve" if r.customer_id == "C03" else "reject")
    summary = run(cfg, approver)
    refs = {c["creditor_reference"] for c in claims(cfg)}
    assert refs == {"F-10123", "F-10115"}  # seed + godkjent; C08 ble avvist
    assert len(summary["claims_created"]) == 1
    # Kunder uten handling skal aldri legges fram for godkjenning.
    assert not {"C09", "C10", "C06"} & set(approver.seen)


def test_rerun_does_not_duplicate(cfg):
    run(cfg, lambda r: "approve")
    first = claims(cfg)
    summary = run(cfg, lambda r: "approve")
    assert summary["claims_created"] == []
    assert summary["recommendations"]["C03"] == "follow_claim"
    assert summary["recommendations"]["C08"] == "follow_claim"
    assert len(claims(cfg)) == len(first) == 3


def test_dry_run_writes_nothing(cfg):
    summary = run(cfg, lambda r: "approve", dry_run=True)
    assert summary["claims_created"] == []
    assert len(claims(cfg)) == 1


def test_no_write_happens_before_approval(cfg, tmp_path):
    import json

    run(cfg, lambda r: "approve")
    path = next((tmp_path / "runs").rglob("audit.jsonl"))
    events = [json.loads(line) for line in path.read_text().splitlines()]
    kinds = [e["event"] for e in events]
    last_decision = max(i for i, k in enumerate(kinds) if k == "decision")
    for i, e in enumerate(events):
        tools = [c["tool"] for c in e.get("calls", [])]
        if "create_claim" in tools:
            assert i > last_decision and e["phase"] == "write"
    read = next(e for e in events if e.get("phase") == "read")
    assert {c["tool"] for c in read["calls"]} == {"list_claims"}
