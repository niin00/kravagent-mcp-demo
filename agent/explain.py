"""Forklaringer for mennesket som skal godkjenne.

Standard er en deterministisk mal. Er ANTHROPIC_API_KEY satt (og --llm brukt),
skriver en språkmodell forklaringen i stedet – men den får bare bevisene
regelmotoren allerede har funnet, og svaret avvises hvis det inneholder et
tall som ikke finnes i bevisene. Da faller vi tilbake på malen.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Protocol

from .policy import Recommendation

# Tall med mellomrom som tusenskille («62 500») eller vanlige sifferfølger.
# Datoer («04.12.2026») blir til delene 04, 12 og 2026.
_NUM = re.compile(r"\d{1,3}(?:[  ]\d{3})+(?!\d)|\d+")


# Tallord som tall. «en» og «ett» er med vilje utelatt: de er også ubestemt
# artikkel («en forglemmelse», «ett år») og ville gitt falske treff. Den
# aksenterte «én» er entydig tall og er med.
_WORDS = {
    "null": 0, "én": 1, "to": 2, "tre": 3, "fire": 4, "fem": 5, "seks": 6,
    "sju": 7, "syv": 7, "åtte": 8, "ni": 9, "ti": 10, "elleve": 11, "tolv": 12,
}
_WORD = re.compile(r"\b(" + "|".join(_WORDS) + r")\b", re.IGNORECASE)


def numbers_in(text: str) -> set[str]:
    """Alle tall i en tekst, som sifre. Hele tallord («fire», «Tre») regnes
    også med, så modellen ikke kan smugle inn et tall ved å skrive det med
    bokstaver."""
    return _digits_in(text) | {str(_WORDS[w.lower()]) for w in _WORD.findall(text)}


def _digits_in(text: str) -> set[str]:
    """Sifrede tall, normalisert (tusenskille og ledende nuller fjernet)."""
    return {re.sub(r"[  ]", "", m).lstrip("0") or "0" for m in _NUM.findall(text)}


def template(rec: Recommendation) -> str:
    why = "; ".join(rec.evidence)
    text = f"{rec.label}: {why}."
    if rec.alternatives:
        alts = "; ".join(f"ikke «{a.lower()}» fordi {w}" for a, w in rec.alternatives)
        text += f" Vurdert og valgt bort: {alts}."
    return text


class LLM(Protocol):
    def complete(self, system: str, prompt: str) -> str: ...


class AnthropicLLM:
    def __init__(self, model: str | None = None):
        import anthropic  # importeres bare når det trengs

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")

    def complete(self, system: str, prompt: str) -> str:
        msg = self.client.messages.create(
            model=self.model,
            max_tokens=300,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()


SYSTEM = (
    "Du forklarer en anbefaling i et kravoppfølgingsverktøy for en norsk kreditor. "
    "Handlingen er allerede valgt; du skal ikke endre eller stille spørsmål ved den. "
    "Skriv 2–3 korte setninger på norsk bokmål: hvorfor denne handlingen, og hvorfor "
    "ikke alternativene. Bruk bare fakta og tall fra bevislisten. Ikke finn på tall, "
    "datoer, navn eller juridiske påstander. Saklig tone, ingen overskrifter. "
    "Hvis listen over alternativer er «(ingen)», skal du ikke nevne alternativer "
    "i det hele tatt."
)


@dataclass
class Explanation:
    text: str
    source: str  # "mal" | "llm" | "mal (llm avvist: ...)"


def explain(rec: Recommendation, llm: LLM | None = None) -> Explanation:
    base = template(rec)
    if llm is None:
        return Explanation(base, "mal")
    evidence_block = "\n".join(f"- {e}" for e in rec.evidence)
    alt_block = "\n".join(f"- {a}: {w}" for a, w in rec.alternatives) or "- (ingen)"
    prompt = (
        f"Kunde: {rec.customer_name}\nValgt handling: {rec.label}\n"
        f"Bevis:\n{evidence_block}\nAlternativer som ble valgt bort:\n{alt_block}\n"
        f"Neste steg: {rec.next_step}"
    )
    try:
        text = llm.complete(SYSTEM, prompt)
    except Exception as e:  # nettverk, kvote, osv. – demoen skal aldri stoppe av dette
        return Explanation(base, f"mal (llm-feil: {type(e).__name__})")
    allowed = numbers_in(prompt)
    unknown = sorted(numbers_in(text) - allowed)
    if not text or unknown:
        return Explanation(base, f"mal (llm avvist: ukjente tall {', '.join(unknown)})")
    return Explanation(text, "llm")
