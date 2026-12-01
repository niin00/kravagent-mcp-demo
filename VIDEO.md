# Manus: 90 sekunder skjermopptak

Forberedelse: `python -m agent reset`, terminal på ca. 110 kolonner, stor skrift, mørkt tema. Ta opp med QuickTime (Fil → Nytt skjermopptak) eller Loom.

| Tid | Skjerm | Si (omtrent) |
|---|---|---|
| 0–10 s | README øverst | «En agent som foreslår én forklart handling per kunde og bare sender krav til inkasso etter godkjenning. Den snakker MCP mot en mock av en kravserver med tre verktøy.» |
| 10–25 s | `python -m agent run` → oversiktstabellen | «Den leser elleve kunder, sjekker først hvilke krav som allerede er overlevert, og gir hver kunde én anbefaling. Bare to av elleve skal til inkasso.» |
| 25–40 s | Kort 1, Bergen Byggrådgivning → `g` | «Her ser du hvorfor: høyt beløp, men kunden betaler normalt i tide. Og hvorfor ikke inkasso: bare 18 dager over forfall.» |
| 40–60 s | Havbris Eiendom (rød ramme) → `g` | «Overlevering er den eneste handlingen som skriver til inkassopartner. Jeg ser nøyaktig hva som sendes før jeg sier ja.» |
| 60–65 s | Tind Media → `h` | «En bestridt faktura blir aldri foreslått overlevert, uansett alder.» |
| 65–75 s | Hopp over resten, avvis Lyngen med `a` → «1 krav opprettet» | «Avvist betyr at ingenting sendes. Alt havner i en revisjonslogg.» |
| 75–85 s | Vent noen sekunder → `python -m agent status` | «Mocken simulerer tid, så kravet har allerede fått inkassovarsel.» |
| 85–90 s | `python -m agent inspect` | «For å koble på den ekte serveren bytter man transport i config og justerer verktøynavnene. Resten står urørt.» |

Valgfritt: kjør med `--llm` for å vise at Claude skriver forklaringen og at teksten kontrolleres mot tallene i bevisene.

Demoen (`demo/demo.mp4` og `demo/demo.gif`) lages skriptet med [VHS](https://github.com/charmbracelet/vhs): `vhs demo/demo.tape`. Opptaket bruker malforklaringer (ikke `--llm`), svarer g/h/a på kortene og viser `status` etter noen sekunder.
