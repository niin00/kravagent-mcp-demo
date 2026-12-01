"""Beslutningslogikk: nøyaktig én anbefalt handling per kunde.

Designvalg: handlingen velges av en eksplisitt, ordnet regelliste – ikke av
en språkmodell. Det gjør valget deterministisk, testbart og revisjonsbart.
Språkmodellen (valgfri, se explain.py) får bare lov til å formulere
forklaringen, og bare med tallene regelmotoren har lagt fram.

Hver regel gir tilbake både hvorfor den slår til og hvorfor den *ikke* slår
til. Det siste brukes til å forklare hvorfor alternativene ble valgt bort
("hvorfor ikke inkasso ennå?"), som ofte er det kreditor faktisk lurer på.

Handlingsvokabularet speiler det Audun beskriver offentlig for sin agent
(kredittgrense, forskudd, SMS, ring kunden, overlevering). Terskler er
konfigurerbare i config.toml og er ment som rimelige startverdier, ikke fasit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from .ledger import CustomerSnapshot, Invoice


class Action(str, Enum):
    FOLLOW_CLAIM = "follow_claim"
    TIGHTEN_TERMS = "tighten_terms"
    NO_ACTION = "no_action"
    HOLD_DISPUTE = "hold_dispute"
    WAIT_FOR_PROMISE = "wait_for_promise"
    HANDOVER = "handover_to_collection"
    FINAL_REMINDER = "final_reminder"
    PAYMENT_PLAN = "offer_payment_plan"
    CALL_CUSTOMER = "call_customer"
    REMINDER = "send_reminder"


LABELS = {
    Action.FOLLOW_CLAIM: "Følg kravet som allerede er overlevert",
    Action.TIGHTEN_TERMS: "Krev forskudd / senk kredittgrensen på nye ordre",
    Action.NO_ACTION: "Ingen handling",
    Action.HOLD_DISPUTE: "Stopp oppfølging – avklar innsigelsen",
    Action.WAIT_FOR_PROMISE: "Vent – kunden har lovet betaling",
    Action.HANDOVER: "Overlever til inkasso",
    Action.FINAL_REMINDER: "Send siste påminnelse (under beløpsgrensen)",
    Action.PAYMENT_PLAN: "Tilby betalingsplan",
    Action.CALL_CUSTOMER: "Ring kunden",
    Action.REMINDER: "Send påminnelse på SMS/e-post",
}

# Handlinger som endrer noe hos inkassopartneren. Disse krever alltid godkjenning.
WRITE_ACTIONS = {Action.HANDOVER}
# Handlinger som ikke gir noen oppgave, og derfor ikke trenger godkjenning.
NO_APPROVAL = {Action.NO_ACTION, Action.FOLLOW_CLAIM, Action.WAIT_FOR_PROMISE}


@dataclass(frozen=True)
class Thresholds:
    handover_min_days: int = 30
    handover_min_reminders: int = 2
    no_response_days: int = 14
    min_claim_amount: float = 1_000
    high_value: float = 50_000
    call_min_days: int = 14
    plan_min_invoices: int = 2
    plan_min_total: float = 50_000
    chronic_avg_days_late: float = 20
    chronic_late_share: float = 0.5
    chronic_min_history: int = 4


@dataclass
class Check:
    fires: bool
    because: list[str] = field(default_factory=list)  # bevis når regelen slår til
    why_not: str = ""  # kort grunn når den ikke slår til
    targets: list[Invoice] = field(default_factory=list)


@dataclass
class Recommendation:
    customer_id: str
    customer_name: str
    action: Action
    label: str
    evidence: list[str]
    alternatives: list[tuple[str, str]]  # (handling, hvorfor ikke)
    targets: list[Invoice]
    requires_approval: bool
    next_step: str
    explanation: str = ""  # fylles av explain.py

    @property
    def is_write(self) -> bool:
        return self.action in WRITE_ACTIONS


def nok(x: float) -> str:
    return f"{x:,.0f} kr".replace(",", " ")


# -- regler -----------------------------------------------------------------
Rule = Callable[[CustomerSnapshot, Thresholds], Check]


def _follow_claim(s: CustomerSnapshot, t: Thresholds) -> Check:
    if s.existing_claims and not s.overdue:
        refs = ", ".join(s.existing_claims)
        return Check(True, [f"{len(s.existing_claims)} faktura(er) er allerede hos inkassopartner ({refs})"])
    return Check(False, why_not="ingen overleverte krav uten ny forfalt saldo")


def _tighten_terms(s: CustomerSnapshot, t: Thresholds) -> Check:
    if s.overdue:
        return Check(False, why_not="kunden har forfalte fakturaer")
    avg, share, n = s.avg_days_late, s.late_share, len(s.paid_history)
    if avg is None or n < t.chronic_min_history:
        return Check(False, why_not="for lite betalingshistorikk")
    if avg >= t.chronic_avg_days_late and (share or 0) >= t.chronic_late_share:
        ev = [
            f"betaler i snitt {avg:.0f} dager etter forfall ({n} fakturaer siste 18 mnd)",
            f"{share:.0%} av fakturaene er betalt mer enn 7 dager for sent",
        ]
        if s.open_invoices:
            ev.append(f"har {nok(sum(i.amount for i in s.open_invoices))} utestående som ikke er forfalt ennå")
        return Check(True, ev)
    return Check(False, why_not=f"betalingshistorikken er grei (snitt {avg:.0f} dager)")


def _no_action(s: CustomerSnapshot, t: Thresholds) -> Check:
    if not s.overdue:
        return Check(True, ["ingen forfalte fakturaer"])
    return Check(False, why_not="kunden har forfalte fakturaer")


def _hold_dispute(s: CustomerSnapshot, t: Thresholds) -> Check:
    if s.disputed:
        inv = s.disputed[0]
        ev = [f"{inv.invoice_no} ({nok(inv.amount)}) er bestridt av kunden"]
        if inv.dispute_reason:
            ev.append(f"innsigelse: «{inv.dispute_reason}»")
        ev.append("et bestridt krav bør avklares før det eventuelt sendes til inkasso")
        return Check(True, ev, targets=s.disputed)
    return Check(False, why_not="ingen innsigelser registrert")


def _wait_for_promise(s: CustomerSnapshot, t: Thresholds) -> Check:
    inv = s.active_promise
    if inv:
        ev = [f"kunden har lovet å betale {inv.invoice_no} innen {inv.promise_date:%d.%m.%Y}"]
        if inv.last_customer_contact:
            ev.append(f"siste kontakt med kunden {inv.last_customer_contact:%d.%m.%Y}")
        return Check(True, ev, targets=[inv])
    return Check(False, why_not="ingen aktive betalingsløfter")


def _handover_candidates(s: CustomerSnapshot, t: Thresholds) -> tuple[list[Invoice], str]:
    """Fakturaer som oppfyller vilkårene for overlevering, og ellers grunnen til at ingen gjør det."""
    out, reasons = [], []
    for inv in sorted(s.overdue, key=lambda i: -i.days_overdue(s.today)):
        days = inv.days_overdue(s.today)
        if inv.disputed:
            reasons.append(f"{inv.invoice_no} er bestridt")
            continue
        if days < t.handover_min_days:
            reasons.append(f"eldste forfall er {days} dager (grense {t.handover_min_days})")
            continue
        if inv.reminders_sent < t.handover_min_reminders:
            reasons.append(f"{inv.invoice_no} har fått {inv.reminders_sent} påminnelse(r) (krav {t.handover_min_reminders})")
            continue
        no_response = (
            inv.last_customer_contact is None
            or (s.today - inv.last_customer_contact).days >= t.no_response_days
        )
        if not (inv.promise_broken or no_response):
            reasons.append("kunden har vært i dialog nylig")
            continue
        out.append(inv)
    return out, (reasons[0] if reasons else "ingen forfalte fakturaer")


def _handover(s: CustomerSnapshot, t: Thresholds) -> Check:
    cands, why = _handover_candidates(s, t)
    cands = [i for i in cands if i.amount >= t.min_claim_amount]
    if not cands:
        small, _ = _handover_candidates(s, t)
        if small:
            return Check(False, why_not=f"beløpet er under grensen på {nok(t.min_claim_amount)}")
        return Check(False, why_not=why)
    inv = cands[0]
    ev = [
        f"{inv.invoice_no} på {nok(inv.amount)} er {inv.days_overdue(s.today)} dager over forfall",
        f"{inv.reminders_sent} påminnelser er sendt uten betaling",
    ]
    if inv.promise_broken:
        ev.append(f"kunden brøt betalingsløftet fra {inv.promise_date:%d.%m.%Y}")
    elif inv.last_customer_contact is None:
        ev.append("kunden har ikke svart på noen henvendelser")
    else:
        ev.append(f"ingen respons siden {inv.last_customer_contact:%d.%m.%Y}")
    if len(cands) > 1:
        ev.append(f"totalt {len(cands)} fakturaer ({nok(sum(i.amount for i in cands))}) oppfyller vilkårene")
    return Check(True, ev, targets=cands)


def _final_reminder(s: CustomerSnapshot, t: Thresholds) -> Check:
    cands, why = _handover_candidates(s, t)
    small = [i for i in cands if i.amount < t.min_claim_amount]
    if small:
        inv = small[0]
        return Check(
            True,
            [
                f"{inv.invoice_no} på {nok(inv.amount)} er {inv.days_overdue(s.today)} dager over forfall",
                f"beløpet er under grensen på {nok(t.min_claim_amount)} for å overlevere til inkasso",
            ],
            targets=small,
        )
    return Check(False, why_not=why)


def _payment_plan(s: CustomerSnapshot, t: Thresholds) -> Check:
    n, total = len(s.overdue), s.overdue_total
    if n >= t.plan_min_invoices and total >= t.plan_min_total:
        ev = [f"{n} forfalte fakturaer hoper seg opp: totalt {nok(total)}"]
        if s.avg_days_late is not None:
            ev.append(f"historisk betaler kunden i snitt {s.avg_days_late:.0f} dager etter forfall – betaler normalt, men henger nå etter")
        last = max((i.last_customer_contact for i in s.overdue if i.last_customer_contact), default=None)
        if last:
            ev.append(f"kunden var i kontakt {last:%d.%m.%Y}, så dialogen er åpen")
        return Check(True, ev, targets=s.overdue)
    if n < t.plan_min_invoices:
        return Check(False, why_not=f"bare {n} forfalt faktura")
    return Check(False, why_not=f"samlet forfalt {nok(total)} er under {nok(t.plan_min_total)}")


def _call_customer(s: CustomerSnapshot, t: Thresholds) -> Check:
    total, days = s.overdue_total, s.max_days_overdue
    if total >= t.high_value and days >= t.call_min_days:
        ev = [f"{nok(total)} forfalt, eldste {days} dager"]
        if s.avg_days_late is not None and s.avg_days_late <= 7:
            ev.append(f"kunden betaler normalt i tide (snitt {s.avg_days_late:.0f} dager) – dette er avvik fra mønsteret")
        ev.append(f"kunde i {s.tenure_years:.0f} år, {nok(s.revenue_12m)} fakturert siste 12 mnd")
        return Check(True, ev, targets=s.overdue)
    if total < t.high_value:
        return Check(False, why_not=f"forfalt beløp {nok(total)} er under {nok(t.high_value)}")
    return Check(False, why_not=f"bare {days} dager over forfall (grense {t.call_min_days})")


def _reminder(s: CustomerSnapshot, t: Thresholds) -> Check:
    if not s.overdue:
        return Check(False, why_not="ingen forfalte fakturaer")
    inv = s.oldest_overdue
    assert inv is not None
    ev = [f"{inv.invoice_no} på {nok(inv.amount)} er {inv.days_overdue(s.today)} dager over forfall"]
    ev.append("ingen påminnelse sendt ennå" if inv.reminders_sent == 0 else f"{inv.reminders_sent} påminnelse(r) sendt")
    if s.avg_days_late is not None and s.avg_days_late <= 7:
        ev.append(f"kunden betaler normalt i tide (snitt {s.avg_days_late:.0f} dager), så trolig en forglemmelse")
    return Check(True, ev, targets=s.overdue)


# Rekkefølgen er prioriteten. Første regel som slår til vinner.
RULES: list[tuple[Action, Rule]] = [
    (Action.FOLLOW_CLAIM, _follow_claim),
    (Action.TIGHTEN_TERMS, _tighten_terms),
    (Action.NO_ACTION, _no_action),
    (Action.HOLD_DISPUTE, _hold_dispute),
    (Action.WAIT_FOR_PROMISE, _wait_for_promise),
    (Action.HANDOVER, _handover),
    (Action.FINAL_REMINDER, _final_reminder),
    (Action.PAYMENT_PLAN, _payment_plan),
    (Action.CALL_CUSTOMER, _call_customer),
    (Action.REMINDER, _reminder),
]
RULE_FN = dict(RULES)

# Hvilke alternativer det er nyttig å forklare bort for hver handling.
COMPARE: dict[Action, list[Action]] = {
    Action.HANDOVER: [Action.CALL_CUSTOMER, Action.PAYMENT_PLAN],
    Action.CALL_CUSTOMER: [Action.HANDOVER, Action.PAYMENT_PLAN],
    Action.PAYMENT_PLAN: [Action.HANDOVER, Action.CALL_CUSTOMER],
    Action.REMINDER: [Action.HANDOVER, Action.CALL_CUSTOMER],
    Action.HOLD_DISPUTE: [Action.HANDOVER],
    Action.WAIT_FOR_PROMISE: [Action.HANDOVER],
    Action.FINAL_REMINDER: [Action.HANDOVER],
}

OUTRANKED_BY = {
    Action.HOLD_DISPUTE: "innsigelsen må avklares først",
    Action.WAIT_FOR_PROMISE: "kunden har et aktivt betalingsløfte",
    Action.HANDOVER: "vilkårene for overlevering er oppfylt",
    Action.PAYMENT_PLAN: "flere fakturaer gjør en samlet plan mer treffsikker",
    Action.CALL_CUSTOMER: "en samtale passer bedre her",
}


def _next_step(action: Action, s: CustomerSnapshot, targets: list[Invoice]) -> str:
    c = s.customer
    refs = ", ".join(i.invoice_no for i in targets) or "–"
    return {
        Action.FOLLOW_CLAIM: "Ingen ny handling. Agenten henter status fra kravserveren.",
        Action.TIGHTEN_TERMS: "Oppdater kundekortet: forskudd eller lavere kredittgrense på neste ordre.",
        Action.NO_ACTION: "Ingenting å gjøre.",
        Action.HOLD_DISPUTE: f"Kontakt {c.email} om innsigelsen og sett purring på pause for {refs}.",
        Action.WAIT_FOR_PROMISE: "Ingen kontakt før fristen. Agenten vurderer kunden på nytt dagen etter.",
        Action.HANDOVER: f"Ved godkjenning opprettes krav for {refs} hos inkassopartner via MCP.",
        Action.FINAL_REMINDER: f"Send siste påminnelse for {refs} til {c.email}; vurder å avskrive hvis den ikke betales.",
        Action.PAYMENT_PLAN: f"Foreslå avdragsplan for {refs} til {c.email}.",
        Action.CALL_CUSTOMER: f"Ring {c.phone} før noe annet skjer.",
        Action.REMINDER: f"Send vennlig påminnelse om {refs} til {c.phone} / {c.email}.",
    }[action]


def recommend(s: CustomerSnapshot, t: Thresholds = Thresholds()) -> Recommendation:
    for action, rule in RULES:
        check = rule(s, t)
        if check.fires:
            break
    else:  # pragma: no cover - REMINDER/NO_ACTION dekker alle tilfeller
        raise RuntimeError("ingen regel slo til")

    evidence = list(check.because)
    if s.existing_claims and action is not Action.FOLLOW_CLAIM:
        evidence.append(f"merk: {', '.join(s.existing_claims)} er allerede hos inkassopartner")

    alternatives = []
    for alt in COMPARE.get(action, []):
        alt_check = RULE_FN[alt](s, t)
        why = OUTRANKED_BY.get(action, "lavere prioritet") if alt_check.fires else alt_check.why_not
        alternatives.append((LABELS[alt], why))

    return Recommendation(
        customer_id=s.customer.customer_id,
        customer_name=s.customer.name,
        action=action,
        label=LABELS[action],
        evidence=evidence,
        alternatives=alternatives,
        targets=check.targets,
        requires_approval=action not in NO_APPROVAL,
        next_step=_next_step(action, s, check.targets),
    )
