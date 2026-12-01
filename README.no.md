# Kravagent over MCP – demo

![Demo: agenten foreslår, et menneske godkjenner](demo/demo.gif)

*[English version](README.md)*

En liten agent som går gjennom en kreditors kundeliste, foreslår **én forklart handling per kunde**, og bare overleverer krav til inkasso etter at et menneske har godkjent det. Agenten snakker med kravserveren over **MCP**, mot en mock-server med tre verktøy: opprett krav, list krav og hent status.

> Uoffisielt hobbyprosjekt. Ikke laget av eller tilknyttet Audun. Mock-serveren er bygd ut fra det som er beskrevet offentlig om Claims API / MCP-serveren (opprett, list, status). Verktøynavn og skjema er gjetninger, og agenten er laget for å kunne kobles på den ekte serveren med kun konfigurasjonsendringer. Alle selskaper og tall i testdataene er oppdiktet.

## Kom i gang

Krever Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m agent run        # interaktiv: godkjenn / avvis / hopp over per kunde
python -m agent status     # følg kravene (mocken simulerer én dag per sekund)
python -m agent reset      # start på nytt
```

Demo-GIF-en lages fra demo/demo.tape med `vhs demo/demo.tape`.

Andre varianter:

```bash
python -m agent run --dry-run                          # godkjenn alt du vil, ingenting sendes
python -m agent run --non-interactive --approve C03    # skriptet kjøring
ANTHROPIC_API_KEY=... python -m agent run --llm        # Claude skriver forklaringene
python -m agent inspect                                # vis verktøy og skjema fra serveren
pytest                                                 # 40 tester, inkl. ende-til-ende over MCP
```

## Hva som skjer

```
 regnskapsdata ──► øyeblikksbilde per kunde ──► regelmotor ──► én anbefaling + bevis + «hvorfor ikke»
 (JSON-uttrekk)     (forfall, historikk,         (ordnet liste,      │
                     løfter, tvister)             terskler i config) ▼
                                                              menneske godkjenner
                                                                     │
       ┌────────── fase 1: LES ─────────┐                            ▼
       │ list_claims (unngå duplikater) │              ┌──── fase 3: SKRIV ─────┐
       └────────────────────────────────┘              │ create_claim           │
                                                       │ get_claim_status       │
                                                       └────────────────────────┘
                                 alt logges til runs/<tid>/audit.jsonl
```

1. **Les.** Agenten kobler til kravserveren og henter eksisterende krav. Fakturaer som allerede er overlevert blir aldri vurdert på nytt.
2. **Foreslå.** For hver kunde bygges et øyeblikksbilde (forfalt beløp, eldste forfall, påminnelser, betalingsløfter, tvister, betalingshistorikk). En ordnet regelliste velger én handling: overlever til inkasso, ring kunden, tilby betalingsplan, send påminnelse, krev forskudd, vent på løfte, stopp ved tvist eller ingen handling.
3. **Godkjenn.** Hver anbefaling vises med bevisene, hvilke alternativer som ble vurdert og hvorfor de ble valgt bort, og for overlevering nøyaktig hva som blir sendt. Ingenting skjer uten et ja.
4. **Skriv.** Først etter godkjenning åpnes en ny tilkobling og `create_claim` kalles. Andre godkjente handlinger blir oppgaver til mennesket (`runs/<tid>/oppgaver.md`). Agenten kontakter aldri skyldner selv.

## Designvalg

**Regelmotoren velger, språkmodellen forklarer.** Hvilken handling som anbefales bestemmes av en eksplisitt, ordnet regelliste (`agent/policy.py`). Den er deterministisk, testbar og lett å revidere. Med `--llm` skriver Claude forklaringen, men får bare bevisene regelmotoren har funnet. Svaret kontrolleres: inneholder det et tall som ikke finnes i bevisene, forkastes det og malteksten brukes i stedet. Feiler API-kallet, brukes også malen.

**«Hvorfor ikke» er like viktig som «hvorfor».** Hver regel returnerer både når den slår til og hvorfor den ikke gjør det. Kreditor ser for eksempel at Bergen Byggrådgivning skal ringes *og* at overlevering ble vurdert men stoppet fordi eldste forfall er 18 dager (grensen er 30).

**Lesing og skriving er adskilt.** Mens mennesket tenker, er det ingen åpen tilkobling til serveren. Skrivefasen kjører bare med det som er godkjent, og testene sjekker at `create_claim` aldri kalles før siste beslutning er tatt.

**Idempotens på to nivåer.** Agenten hopper over fakturaer som allerede har krav, og serveren returnerer samme krav hvis samme fakturanummer sendes to ganger.

**Tvister stopper alt.** En bestridt faktura blir ikke foreslått overlevert, uansett alder eller antall påminnelser (eget testtilfelle).

**Revisjonslogg.** Hver kjøring skriver `audit.jsonl` med anbefalinger, bevis, beslutninger og alle MCP-kall med argumenter og svar.

## Testdataene

`data/ledger.json` er et oppdiktet regnskapsuttrekk for «Fjellvind Kontorservice AS»: 11 kunder og 124 fakturaer, hvorav de fleste er betalt historikk. Hver kunde er laget for å vise én type beslutning:

| Kunde | Situasjon | Anbefaling |
|---|---|---|
| Bergen Byggrådgivning | 62 500 kr, 18 dager, betaler normalt i tide | Ring kunden |
| Solsiden Kafé | 8 900 kr, 4 dager, ingen påminnelse ennå | Påminnelse på SMS/e-post |
| Havbris Eiendom | 47 dager, 2 påminnelser, brutt betalingsløfte | **Overlever til inkasso** |
| Nordkapp Logistikk | 3 fakturaer, 96 000 kr, i dialog | Tilby betalingsplan |
| Tind Media | Bestridt faktura | Stopp, avklar innsigelsen |
| Fjordkanten Tannklinikk | Har lovet å betale om 3 dager | Vent |
| Kvitfjell Arkitekter | Ingenting forfalt, men betaler i snitt 28 dager for sent | Krev forskudd / lavere kredittgrense |
| Lyngen Regnskap | 62 dager, 2 påminnelser, ingen respons | **Overlever til inkasso** |
| Elvebredden Barnehage | Alt betalt | Ingen handling |
| Stryn Transport | Allerede overlevert | Følg kravet |
| Mjøsa Blomster | 650 kr, 35 dager | Siste påminnelse (under beløpsgrensen) |

Regenerer med `python scripts/make_testdata.py`. Tersklene ligger i `config.example.toml`.

## Koble til den ekte serveren

1. Kopier `config.example.toml` til `config.toml`.
2. Under `[server]`: sett `transport = "http"`, `url` og `token_env` (navnet på miljøvariabelen som holder API-nøkkelen). Agenten sender den som `Authorization: Bearer …`.
3. Kjør `python -m agent inspect`. Den lister verktøyene og skjemaene serveren faktisk tilbyr og sier fra hvis navnene i `[tools]` ikke finnes.
4. Juster `[tools]` og eventuelt `Adapter` i `agent/claims.py` (argumentene til `create_claim` og hvordan svar leses). Regelmotor, godkjenning og logg trenger ingen endring.
5. Kjør først med `--dry-run`.

Mock-serveren kan også kjøres over HTTP for å teste den veien: `python -m mock_server.server --http 8765` og `url = "http://127.0.0.1:8765/mcp"`.

## Struktur

```
agent/
  ledger.py    regnskapsdata → øyeblikksbilde per kunde
  policy.py    ordnet regelliste, én handling, bevis og «hvorfor ikke»
  explain.py   malforklaring, valgfri Claude-forklaring med tallkontroll
  claims.py    MCP-klient (stdio/HTTP), verktøy-mapping, Adapter
  audit.py     revisjonslogg (JSONL)
  cli.py       run / status / inspect / reset
mock_server/
  server.py    MCP-server med create_claim, list_claims, get_claim_status
  store.py     validering (bl.a. MOD11 på org.nr), idempotens, simulert statusløp
data/          fiktive testdata + ett forhåndsoverlevert krav
tests/         regler, server og ende-til-ende over ekte MCP stdio
```

## Begrensninger og veien videre

- Statusløpet i mocken (registrert → inkassovarsel → betalingsoppfordring → utfall) er forenklet og ikke juridisk presist.
- Reglene er rimelige startverdier, ikke kalibrert. Med ekte utfallsdata ville jeg målt hvilke anbefalinger som faktisk førte til betaling, og justert tersklene ut fra det.
- Godkjenning skjer i terminalen. I et produkt ville det vært en kø i UI-et, med samme logg.
- Datakilden er en JSON-fil. Neste steg er å lese direkte fra Tripletex eller Fiken.
