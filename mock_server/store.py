"""Tilstand for mock-kravserveren.

Lagrer krav i en JSON-fil slik at flere agentkjøringer ser samme krav.
Status utledes fra simulert alder, så en demo kan vise at et krav beveger
seg gjennom et inkassoløp uten at noen må trykke på noe.

Alt her er fiktivt og forenklet. Statusløpet er en illustrasjon, ikke en
beskrivelse av hvordan Audun faktisk modellerer krav.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

# (dag, status, beskrivelse) – simulerte dager etter registrering.
TIMELINE: list[tuple[int, str, str]] = [
    (0, "registrert", "Kravet er mottatt og validert."),
    (1, "inkassovarsel_sendt", "Inkassovarsel sendt til skyldner (14 dagers frist)."),
    (15, "betalingsoppfordring_sendt", "Betalingsoppfordring sendt til skyldner."),
]
# Siste steg avhenger av kravet (deterministisk per referanse).
FINAL_DAY = 29
FINAL_OUTCOMES = [
    ("betalt", "Skyldner har betalt. Beløpet utbetales til kreditor."),
    ("betalingsplan_avtalt", "Skyldner har fått innvilget betalingsplan."),
    ("klar_for_rettslig", "Ingen betaling. Kravet kan sendes til rettslig inkasso etter godkjenning."),
]

STATUSES = [s for _, s, _ in TIMELINE] + [s for s, _ in FINAL_OUTCOMES]


class ClaimError(ValueError):
    """Valideringsfeil som returneres til klienten som verktøyfeil."""


def valid_org_no(org_no: str) -> bool:
    """Norsk organisasjonsnummer: 9 siffer med MOD11-kontrollsiffer."""
    digits = org_no.replace(" ", "")
    if len(digits) != 9 or not digits.isdigit():
        return False
    weights = [3, 2, 7, 6, 5, 4, 3, 2]
    remainder = sum(int(d) * w for d, w in zip(digits[:8], weights)) % 11
    check = 0 if remainder == 0 else 11 - remainder
    return check != 10 and check == int(digits[8])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class StoreConfig:
    path: Path
    days_per_second: float = 0.0  # 0 = statisk; 1.0 = ett sekund er én dag
    seed_path: Path | None = None


class ClaimStore:
    def __init__(self, cfg: StoreConfig, clock: Callable[[], datetime] = _utcnow):
        self.cfg = cfg
        self.clock = clock
        self._lock = threading.Lock()
        self.cfg.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.cfg.path.exists():
            seed = []
            if cfg.seed_path and cfg.seed_path.exists():
                seed = json.loads(cfg.seed_path.read_text(encoding="utf-8"))["claims"]
                now = self.clock().isoformat()
                for c in seed:
                    c.setdefault("created_at", now)
            self._write(seed)

    # -- lagring -----------------------------------------------------------
    def _read(self) -> list[dict[str, Any]]:
        return json.loads(self.cfg.path.read_text(encoding="utf-8"))

    def _write(self, claims: list[dict[str, Any]]) -> None:
        tmp = self.cfg.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(claims, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.cfg.path)

    # -- statusberegning ---------------------------------------------------
    def _sim_days(self, claim: dict[str, Any]) -> int:
        created = datetime.fromisoformat(claim["created_at"])
        elapsed = (self.clock() - created).total_seconds() * self.cfg.days_per_second
        return int(elapsed) + int(claim.get("age_offset_days", 0))

    @staticmethod
    def _final_outcome(ref: str) -> tuple[str, str]:
        h = int(hashlib.sha256(ref.encode()).hexdigest(), 16)
        return FINAL_OUTCOMES[h % len(FINAL_OUTCOMES)]

    def _timeline(self, claim: dict[str, Any]) -> list[dict[str, Any]]:
        days = self._sim_days(claim)
        events = [
            {"day": d, "status": s, "description": desc}
            for d, s, desc in TIMELINE
            if d <= days
        ]
        if days >= FINAL_DAY:
            s, desc = self._final_outcome(claim["creditor_reference"])
            events.append({"day": FINAL_DAY, "status": s, "description": desc})
        return events

    def _view(self, claim: dict[str, Any], with_timeline: bool = False) -> dict[str, Any]:
        timeline = self._timeline(claim)
        out = {
            "claim_id": claim["claim_id"],
            "creditor_reference": claim["creditor_reference"],
            "debtor_name": claim["debtor"]["name"],
            "principal_amount": claim["principal_amount"],
            "currency": claim["currency"],
            "status": timeline[-1]["status"],
            "status_description": timeline[-1]["description"],
            "created_at": claim["created_at"],
        }
        if with_timeline:
            out["timeline"] = timeline
            out["debtor"] = claim["debtor"]
            out["due_date"] = claim["due_date"]
        return out

    # -- operasjoner -------------------------------------------------------
    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        ref = (payload.get("creditor_reference") or "").strip()
        debtor = payload.get("debtor") or {}
        amount = payload.get("principal_amount")
        currency = (payload.get("currency") or "NOK").upper()

        problems = []
        if not ref:
            problems.append("creditor_reference mangler")
        if not debtor.get("name"):
            problems.append("debtor.name mangler")
        org_no = debtor.get("org_no")
        if org_no and not valid_org_no(org_no):
            problems.append(f"debtor.org_no {org_no!r} er ikke et gyldig organisasjonsnummer")
        if not (debtor.get("email") or debtor.get("address")):
            problems.append("debtor trenger e-post eller adresse")
        if not isinstance(amount, (int, float)) or amount <= 0:
            problems.append("principal_amount må være et positivt tall")
        if currency != "NOK":
            problems.append("kun NOK støttes i mocken")
        try:
            due = date.fromisoformat(payload.get("due_date", ""))
            if due >= self.clock().date():
                problems.append("kravet er ikke forfalt (due_date er ikke passert)")
        except ValueError:
            problems.append("due_date må være ISO-dato (ÅÅÅÅ-MM-DD)")
        if problems:
            raise ClaimError("; ".join(problems))

        with self._lock:
            claims = self._read()
            for c in claims:
                if c["creditor_reference"] == ref:
                    # Idempotent: samme fakturareferanse gir samme krav tilbake.
                    return {**self._view(c), "duplicate": True}
            claim = {
                "claim_id": "clm_" + uuid.uuid4().hex[:12],
                "creditor_reference": ref,
                "debtor": debtor,
                "principal_amount": float(amount),
                "currency": currency,
                "invoice_date": payload.get("invoice_date"),
                "due_date": payload["due_date"],
                "description": payload.get("description", ""),
                "created_at": self.clock().isoformat(),
            }
            claims.append(claim)
            self._write(claims)
        return {**self._view(claim), "duplicate": False}

    def list(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if status and status not in STATUSES:
            raise ClaimError(f"ukjent status {status!r}. Gyldige: {', '.join(STATUSES)}")
        views = [self._view(c) for c in self._read()]
        if status:
            views = [v for v in views if v["status"] == status]
        return views[: max(1, min(limit, 200))]

    def get(self, claim_id: str) -> dict[str, Any]:
        for c in self._read():
            if c["claim_id"] == claim_id:
                return self._view(c, with_timeline=True)
        raise ClaimError(f"fant ikke krav {claim_id!r}")
