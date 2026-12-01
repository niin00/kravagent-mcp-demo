import json
from datetime import date
from pathlib import Path

import pytest

from agent.explain import SYSTEM, explain, numbers_in, template
from agent.ledger import build_snapshots, load_ledger
from agent.policy import Action, Thresholds, recommend

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 1)


@pytest.fixture(scope="module")
def recs():
    _, customers, invoices = load_ledger(ROOT / "data" / "ledger.json")
    claims = json.loads((ROOT / "data" / "seed_claims.json").read_text())["claims"]
    return {r.customer_id: r for r in (recommend(s) for s in build_snapshots(customers, invoices, TODAY, claims))}


EXPECTED = {
    "C01": Action.CALL_CUSTOMER,
    "C02": Action.REMINDER,
    "C03": Action.HANDOVER,
    "C04": Action.PAYMENT_PLAN,
    "C05": Action.HOLD_DISPUTE,
    "C06": Action.WAIT_FOR_PROMISE,
    "C07": Action.TIGHTEN_TERMS,
    "C08": Action.HANDOVER,
    "C09": Action.NO_ACTION,
    "C10": Action.FOLLOW_CLAIM,
    "C11": Action.FINAL_REMINDER,
}


@pytest.mark.parametrize("cid,action", EXPECTED.items())
def test_one_action_per_scenario(recs, cid, action):
    assert recs[cid].action is action


def test_every_customer_gets_exactly_one_recommendation(recs):
    assert set(recs) == set(EXPECTED)


def test_every_recommendation_has_evidence(recs):
    for r in recs.values():
        assert r.evidence, r.customer_id


def test_only_handover_writes(recs):
    assert {cid for cid, r in recs.items() if r.is_write} == {"C03", "C08"}


def test_disputed_invoice_is_never_handed_over():
    _, customers, invoices = load_ledger(ROOT / "data" / "ledger.json")
    # Gjør tvisten 90 dager gammel med mange påminnelser – skal fortsatt ikke overleveres.
    invoices = [
        i if not i.disputed else type(i)(**{**i.__dict__, "due_date": date(2026, 9, 1), "reminders_sent": 5})
        for i in invoices
    ]
    snap = next(s for s in build_snapshots(customers, invoices, TODAY) if s.customer.customer_id == "C05")
    assert recommend(snap).action is Action.HOLD_DISPUTE


def test_already_claimed_invoice_is_excluded(recs):
    r = recs["C10"]
    assert r.targets == []
    assert "F-10123" in r.evidence[0]


def test_alternatives_explain_why_not_handover(recs):
    alts = dict(recs["C01"].alternatives)
    assert "18 dager" in alts["Overlever til inkasso"]


def test_thresholds_are_configurable():
    _, customers, invoices = load_ledger(ROOT / "data" / "ledger.json")
    snap = next(s for s in build_snapshots(customers, invoices, TODAY) if s.customer.customer_id == "C11")
    assert recommend(snap, Thresholds(min_claim_amount=500)).action is Action.HANDOVER


# -- forklaringer ---------------------------------------------------------------
class FakeLLM:
    def __init__(self, text):
        self.text = text

    def complete(self, system, prompt):
        return self.text


def test_numbers_in_handles_thousands_and_dates():
    assert numbers_in("62 500 kr innen 04.12.2026") == {"62500", "4", "12", "2026"}


def test_numbers_in_normalizes_number_words():
    assert numbers_in("Fire fakturaer og åtte dager, ti til") == {"4", "8", "10"}
    # «en» er ubestemt artikkel og skal ikke bli til 1; «én» er tall.
    assert numbers_in("en forglemmelse") == set()
    assert numbers_in("bare én faktura") == {"1"}
    assert numbers_in("treffsikker") == set()  # hele ord, ikke delstrenger


def test_llm_text_rejected_when_it_spells_out_unknown_number(recs):
    ex = explain(recs["C03"], FakeLLM("Kunden har fire fakturaer til forfall på 34 200 kr."))
    assert ex.source.startswith("mal (llm avvist")
    assert "4" in ex.source


def test_llm_text_accepts_spelled_out_number_present_in_evidence(recs):
    r = recs["C04"]
    assert "3" in numbers_in(" ".join(r.evidence))
    ex = explain(r, FakeLLM("Kunden har tre forfalte fakturaer på til sammen 96 000 kr."))
    assert ex.source == "llm"


def test_system_prompt_forbids_alternatives_when_none():
    assert "(ingen)" in SYSTEM


def test_llm_text_used_when_grounded(recs):
    r = recs["C03"]
    ex = explain(r, FakeLLM("Kunden brøt løftet og har fått 2 påminnelser på 34 200 kr."))
    assert ex.source == "llm"


def test_llm_text_rejected_when_it_invents_numbers(recs):
    r = recs["C03"]
    ex = explain(r, FakeLLM("Kunden skylder 99 000 kr."))
    assert ex.source.startswith("mal (llm avvist")
    assert ex.text == template(r)


def test_llm_failure_falls_back(recs):
    class Boom:
        def complete(self, system, prompt):
            raise ConnectionError("nett nede")

    assert explain(recs["C01"], Boom()).source.startswith("mal (llm-feil")
