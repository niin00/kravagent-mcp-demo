"""Leser fakturagrunnlaget og bygger ett øyeblikksbilde per kunde.

Kilden er en JSON-fil i et Fiken/Tripletex-lignende format. I en ekte
integrasjon byttes `load_ledger` ut med et kall mot regnskapssystemet; resten
av agenten ser bare `CustomerSnapshot`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from statistics import mean
from typing import Any


@dataclass(frozen=True)
class Invoice:
    invoice_no: str
    customer_id: str
    issue_date: date
    due_date: date
    amount: float
    paid_date: date | None
    reminders_sent: int = 0
    disputed: bool = False
    dispute_reason: str | None = None
    promise_date: date | None = None
    promise_broken: bool = False
    last_customer_contact: date | None = None

    def days_overdue(self, today: date) -> int:
        return (today - self.due_date).days if self.paid_date is None else 0

    @property
    def is_open(self) -> bool:
        return self.paid_date is None


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    org_no: str
    email: str
    phone: str
    address: str
    customer_since: date


@dataclass
class CustomerSnapshot:
    """Alt agenten vet om én kunde på en gitt dag."""

    customer: Customer
    today: date
    open_invoices: list[Invoice] = field(default_factory=list)
    overdue: list[Invoice] = field(default_factory=list)  # forfalte som IKKE er overlevert
    paid_history: list[Invoice] = field(default_factory=list)
    existing_claims: dict[str, dict[str, Any]] = field(default_factory=dict)  # invoice_no -> claim

    # -- avledede signaler -------------------------------------------------
    @property
    def overdue_total(self) -> float:
        return sum(i.amount for i in self.overdue)

    @property
    def oldest_overdue(self) -> Invoice | None:
        return max(self.overdue, key=lambda i: i.days_overdue(self.today), default=None)

    @property
    def max_days_overdue(self) -> int:
        inv = self.oldest_overdue
        return inv.days_overdue(self.today) if inv else 0

    @property
    def avg_days_late(self) -> float | None:
        if not self.paid_history:
            return None
        return mean((i.paid_date - i.due_date).days for i in self.paid_history)  # type: ignore[operator]

    @property
    def late_share(self) -> float | None:
        """Andel historiske fakturaer betalt mer enn 7 dager etter forfall."""
        if not self.paid_history:
            return None
        late = sum(1 for i in self.paid_history if (i.paid_date - i.due_date).days > 7)  # type: ignore[operator]
        return late / len(self.paid_history)

    @property
    def tenure_years(self) -> float:
        return (self.today - self.customer.customer_since).days / 365.25

    @property
    def revenue_12m(self) -> float:
        return sum(
            i.amount for i in self.paid_history + self.open_invoices
            if (self.today - i.issue_date).days <= 365
        )

    @property
    def disputed(self) -> list[Invoice]:
        return [i for i in self.overdue if i.disputed]

    @property
    def active_promise(self) -> Invoice | None:
        for i in self.overdue:
            if i.promise_date and i.promise_date >= self.today and not i.promise_broken:
                return i
        return None

    @property
    def broken_promise(self) -> bool:
        return any(i.promise_broken for i in self.overdue)


def _d(v: str | None) -> date | None:
    return date.fromisoformat(v) if v else None


def load_ledger(path: Path) -> tuple[dict[str, Any], list[Customer], list[Invoice]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    customers = [
        Customer(
            customer_id=c["customer_id"], name=c["name"], org_no=c["org_no"], email=c["email"],
            phone=c["phone"], address=c["address"], customer_since=date.fromisoformat(c["customer_since"]),
        )
        for c in raw["customers"]
    ]
    invoices = [
        Invoice(
            invoice_no=i["invoice_no"], customer_id=i["customer_id"],
            issue_date=date.fromisoformat(i["issue_date"]), due_date=date.fromisoformat(i["due_date"]),
            amount=float(i["amount"]), paid_date=_d(i.get("paid_date")),
            reminders_sent=int(i.get("reminders_sent", 0)), disputed=bool(i.get("disputed", False)),
            dispute_reason=i.get("dispute_reason"), promise_date=_d(i.get("promise_date")),
            promise_broken=bool(i.get("promise_broken", False)),
            last_customer_contact=_d(i.get("last_customer_contact")),
        )
        for i in raw["invoices"]
    ]
    meta = {k: raw[k] for k in ("source", "as_of", "creditor") if k in raw}
    return meta, customers, invoices


def build_snapshots(
    customers: list[Customer],
    invoices: list[Invoice],
    today: date,
    claims: list[dict[str, Any]] | None = None,
) -> list[CustomerSnapshot]:
    claims_by_ref = {c["creditor_reference"]: c for c in (claims or [])}
    snaps = {c.customer_id: CustomerSnapshot(customer=c, today=today) for c in customers}
    for inv in invoices:
        s = snaps.get(inv.customer_id)
        if s is None:
            continue
        if inv.is_open:
            s.open_invoices.append(inv)
            if inv.invoice_no in claims_by_ref:
                # Allerede overlevert: følges via kravserveren, ikke vurderes på nytt.
                s.existing_claims[inv.invoice_no] = claims_by_ref[inv.invoice_no]
            elif inv.due_date < today:
                s.overdue.append(inv)
        else:
            s.paid_history.append(inv)
    return list(snaps.values())
