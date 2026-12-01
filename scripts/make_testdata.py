"""Genererer fiktive testdata: data/ledger.json og data/seed_claims.json.

Alle selskaper, personer og tall er oppdiktet. Organisasjonsnumrene har
gyldig MOD11-kontrollsiffer, men er tilfeldig valgt og er ikke ment å
peke på ekte virksomheter.

Hvert kundescenario er laget for å trigge én bestemt anbefaling, slik at
demoen viser hele bredden i beslutningslogikken.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AS_OF = date(2026, 12, 1)
rng = random.Random(42)


def org_no(seed: int) -> str:
    weights = [3, 2, 7, 6, 5, 4, 3, 2]
    n = seed
    while True:
        base = f"9{n:07d}"[:8]
        r = sum(int(d) * w for d, w in zip(base, weights)) % 11
        check = 0 if r == 0 else 11 - r
        if check != 10:
            return base + str(check)
        n += 1


def d(days_before: int) -> str:
    return (AS_OF - timedelta(days=days_before)).isoformat()


# (id, navn, kunde_siden, gj.snitt dager forsinket historisk, antall historiske fakturaer, typisk beløp)
CUSTOMERS = [
    ("C01", "Bergen Byggrådgivning AS", "2019-03-01", 2, 14, 55_000),
    ("C02", "Solsiden Kafé AS", "2023-06-15", 4, 10, 7_500),
    ("C03", "Havbris Eiendom AS", "2022-01-10", 12, 8, 30_000),
    ("C04", "Nordkapp Logistikk AS", "2020-09-01", 6, 16, 30_000),
    ("C05", "Tind Media AS", "2024-02-01", 3, 6, 25_000),
    ("C06", "Fjordkanten Tannklinikk AS", "2021-05-20", 5, 12, 12_000),
    ("C07", "Kvitfjell Arkitekter AS", "2022-08-01", 28, 9, 40_000),
    ("C08", "Lyngen Regnskap AS", "2023-11-01", 15, 5, 14_000),
    ("C09", "Elvebredden Barnehage SA", "2018-08-15", 1, 18, 9_000),
    ("C10", "Stryn Transport AS", "2021-03-01", 18, 10, 45_000),
    ("C11", "Mjøsa Blomster", "2025-02-01", 9, 4, 700),
]

customers = []
for i, (cid, name, since, _, _, _) in enumerate(CUSTOMERS):
    slug = name.lower().split()[0].replace("ø", "o").replace("å", "a").replace("æ", "ae")
    customers.append(
        {
            "customer_id": cid,
            "name": name,
            "org_no": org_no(1_234_000 + i * 7919),
            "email": f"faktura@{slug}.example",
            "phone": f"+47 4{rng.randint(1000000, 9999999)}",
            "address": f"{rng.choice(['Strandgaten', 'Kong Oscars gate', 'Torgallmenningen', 'Nygårdsgaten'])} {rng.randint(1, 80)}, Bergen",
            "customer_since": since,
        }
    )

invoices = []
inv_no = 10_000


def next_no() -> str:
    global inv_no
    inv_no += 1
    return f"F-{inv_no}"


# Historikk: betalte fakturaer siste 18 måneder.
for cid, _, _, avg_late, n_hist, typical in CUSTOMERS:
    for k in range(n_hist):
        issue_before = 60 + int(480 * (k + 1) / (n_hist + 1))
        issue = AS_OF - timedelta(days=issue_before)
        due = issue + timedelta(days=14)
        late = max(-3, int(rng.gauss(avg_late, max(1, avg_late / 3))))
        paid = due + timedelta(days=late)
        amount = round(typical * rng.uniform(0.7, 1.3), -2)
        invoices.append(
            {
                "invoice_no": next_no(),
                "customer_id": cid,
                "issue_date": issue.isoformat(),
                "due_date": due.isoformat(),
                "amount": amount,
                "paid_date": paid.isoformat(),
                "reminders_sent": 1 if late > 10 else 0,
            }
        )


def open_invoice(cid: str, days_overdue: int, amount: float, **extra) -> None:
    due = AS_OF - timedelta(days=days_overdue)
    issue = due - timedelta(days=14)
    invoices.append(
        {
            "invoice_no": next_no(),
            "customer_id": cid,
            "issue_date": issue.isoformat(),
            "due_date": due.isoformat(),
            "amount": float(amount),
            "paid_date": None,
            "reminders_sent": extra.pop("reminders_sent", 0),
            **extra,
        }
    )


# --- Åpne fakturaer per scenario -----------------------------------------
# C01: høy verdi, pålitelig kunde, 18 dager over → ring kunden
open_invoice("C01", 18, 62_500, reminders_sent=1, last_customer_contact=None)
# C02: tidlig, liten, ingen påminnelse ennå → påminnelse på SMS
open_invoice("C02", 4, 8_900)
# C03: 47 dager, to påminnelser, brutt betalingsløfte → overlever til inkasso
open_invoice(
    "C03", 47, 34_200, reminders_sent=2, promise_date=d(20), promise_broken=True,
    last_customer_contact=d(26),
)
# C04: tre åpne fakturaer som hoper seg opp → tilby betalingsplan
open_invoice("C04", 25, 31_000, reminders_sent=1, last_customer_contact=d(6))
open_invoice("C04", 11, 33_500, reminders_sent=1, last_customer_contact=d(6))
open_invoice("C04", 3, 31_500)
# C05: bestridt faktura → stopp, avklar innsigelsen
open_invoice(
    "C05", 21, 27_000, reminders_sent=1, disputed=True,
    dispute_reason="Kunden mener leveransen manglet to av fem avtalte videoer.",
)
# C06: lovet betaling om tre dager → vent
open_invoice("C06", 12, 11_800, reminders_sent=1, promise_date=(AS_OF + timedelta(days=3)).isoformat(),
             last_customer_contact=d(2))
# C07: ingenting forfalt, men kronisk sen betaler og ny ordre ute → stram inn betingelser
invoices.append(
    {
        "invoice_no": next_no(), "customer_id": "C07", "issue_date": d(5),
        "due_date": (AS_OF + timedelta(days=9)).isoformat(), "amount": 48_000.0,
        "paid_date": None, "reminders_sent": 0,
    }
)
# C08: 62 dager, to påminnelser, ingen respons → overlever til inkasso
open_invoice("C08", 62, 15_400, reminders_sent=2, last_customer_contact=None)
# C09: alt betalt → ingen handling
# C10: allerede overlevert (finnes i seed_claims) → følg status
open_invoice("C10", 40, 41_250, reminders_sent=2, last_customer_contact=None)
c10_invoice = invoices[-1]
# C11: lite beløp under terskel → siste påminnelse i stedet for inkasso
open_invoice("C11", 35, 650, reminders_sent=2, last_customer_contact=None)

ledger = {
    "source": "fiktivt regnskapsuttrekk (Fiken/Tripletex-lignende format)",
    "as_of": AS_OF.isoformat(),
    "creditor": {"name": "Fjellvind Kontorservice AS", "org_no": org_no(7_777_000)},
    "customers": customers,
    "invoices": invoices,
}

c10 = next(c for c in customers if c["customer_id"] == "C10")
seed_claims = {
    "claims": [
        {
            "claim_id": "clm_seed00stryn",
            "creditor_reference": c10_invoice["invoice_no"],
            "debtor": {"name": c10["name"], "org_no": c10["org_no"], "email": c10["email"]},
            "principal_amount": c10_invoice["amount"],
            "currency": "NOK",
            "invoice_date": c10_invoice["issue_date"],
            "due_date": c10_invoice["due_date"],
            "description": "Overlevert manuelt forrige uke",
            "age_offset_days": 16,
        }
    ]
}

(ROOT / "data").mkdir(exist_ok=True)
(ROOT / "data" / "ledger.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
(ROOT / "data" / "seed_claims.json").write_text(json.dumps(seed_claims, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"Skrev {len(customers)} kunder og {len(invoices)} fakturaer (as_of {AS_OF}).")
