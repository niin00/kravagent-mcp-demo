# Debt-collection agent over MCP – demo

![Demo: the agent proposes, a human approves](demo/demo.gif)

*[Norsk versjon](README.no.md)*

A small agent that goes through a creditor's customer list, proposes **one explained action per customer**, and only hands claims over to debt collection after a human has approved it. The agent talks to the claims server over **MCP**, here a mock server with three tools: create claim, list claims and get claim status.

> Unofficial side project. Not made by or affiliated with Audun. The mock server is modelled on what is publicly described about its Claims API / MCP server (create, list, status). Tool names and schemas are guesses, and the agent is built so it can be pointed at the real server with configuration changes only. All companies and figures in the test data are fictional.

The domain is Norwegian debt collection (*inkasso*), so the terminal UI, code comments and test data are in Norwegian. This README is the English entry point.

## Quick start

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m agent run        # interactive: approve / reject / skip per customer
python -m agent status     # follow the claims (the mock simulates one day per second)
python -m agent reset      # start over
```

The demo GIF is generated from demo/demo.tape with `vhs demo/demo.tape`.

Other options:

```bash
python -m agent run --dry-run                          # approve anything, nothing is sent
python -m agent run --non-interactive --approve C03    # scripted run
ANTHROPIC_API_KEY=... python -m agent run --llm        # Claude writes the explanations
python -m agent inspect                                # list the server's tools and schemas
pytest                                                 # 40 tests, incl. end-to-end over MCP
```

## What happens

```
 ledger data ──► snapshot per customer ──► rule engine ──► one recommendation + evidence + "why not"
 (JSON export)    (overdue, history,        (ordered list,        │
                   promises, disputes)       thresholds in config) ▼
                                                           human approves
                                                                  │
       ┌────────── phase 1: READ ──────────┐                      ▼
       │ list_claims (avoid duplicates)    │          ┌──── phase 3: WRITE ────┐
       └───────────────────────────────────┘          │ create_claim           │
                                                      │ get_claim_status       │
                                                      └────────────────────────┘
                             everything is logged to runs/<time>/audit.jsonl
```

1. **Read.** The agent connects to the claims server and fetches existing claims. Invoices that have already been handed over are never evaluated again.
2. **Propose.** For each customer it builds a snapshot (overdue amount, oldest overdue invoice, reminders sent, payment promises, disputes, payment history). An ordered rule list picks one action: hand over to collection, call the customer, offer a payment plan, send a reminder, require prepayment, wait for a promise, pause on dispute, or do nothing.
3. **Approve.** Each recommendation is shown with its evidence, which alternatives were considered and why they were ruled out, and, for a handover, exactly what will be sent. Nothing happens without a yes.
4. **Write.** Only after approval does the agent open a new connection and call `create_claim`. Other approved actions become tasks for the human (`runs/<time>/oppgaver.md`). The agent never contacts the debtor itself.

## Design choices

**The rule engine decides, the language model explains.** Which action is recommended is decided by an explicit, ordered rule list (`agent/policy.py`). It is deterministic, testable and easy to audit. With `--llm`, Claude writes the explanation, but it only gets the evidence the rule engine found. The answer is checked: if it contains a number that is not in the evidence, it is discarded and the template text is used instead. If the API call fails, the template is used as well.

**"Why not" matters as much as "why".** Every rule returns both when it fires and why it doesn't. The creditor sees, for example, that Bergen Byggrådgivning should be called *and* that a handover was considered but stopped because the oldest invoice is only 18 days overdue (the threshold is 30).

**Reading and writing are separated.** While the human is deciding, no connection to the server is open. The write phase runs only with what was approved, and the tests check that `create_claim` is never called before the last decision has been made.

**Idempotency at two levels.** The agent skips invoices that already have a claim, and the server returns the same claim if the same invoice number is sent twice.

**Disputes stop everything.** A disputed invoice is never proposed for handover, regardless of age or number of reminders (covered by its own test).

**Audit log.** Every run writes `audit.jsonl` with recommendations, evidence, decisions and every MCP call with arguments and responses.

## Test data

`data/ledger.json` is a fictional accounting export for "Fjellvind Kontorservice AS": 11 customers and 124 invoices, most of them paid history. Each customer is designed to show one kind of decision:

| Customer | Situation | Recommendation |
|---|---|---|
| Bergen Byggrådgivning | NOK 62,500, 18 days, normally pays on time | Call the customer |
| Solsiden Kafé | NOK 8,900, 4 days, no reminder yet | Reminder by SMS/email |
| Havbris Eiendom | 47 days, 2 reminders, broken payment promise | **Hand over to collection** |
| Nordkapp Logistikk | 3 invoices, NOK 96,000, in dialogue | Offer a payment plan |
| Tind Media | Disputed invoice | Pause, resolve the dispute |
| Fjordkanten Tannklinikk | Promised to pay in 3 days | Wait |
| Kvitfjell Arkitekter | Nothing overdue, but pays 28 days late on average | Require prepayment / lower credit limit |
| Lyngen Regnskap | 62 days, 2 reminders, no response | **Hand over to collection** |
| Elvebredden Barnehage | Everything paid | No action |
| Stryn Transport | Already handed over | Follow the claim |
| Mjøsa Blomster | NOK 650, 35 days | Final reminder (below the amount threshold) |

Regenerate with `python scripts/make_testdata.py`. Thresholds live in `config.example.toml`.

## Connecting to the real server

1. Copy `config.example.toml` to `config.toml` (it is git-ignored).
2. Under `[server]`: set `transport = "http"`, `url` and `token_env` (the name of the environment variable that holds the API key). The agent sends it as `Authorization: Bearer …`. Never put the key itself in a file.
3. Run `python -m agent inspect`. It lists the tools and schemas the server actually offers and warns if the names in `[tools]` don't exist.
4. Adjust `[tools]` and, if needed, `Adapter` in `agent/claims.py` (the arguments to `create_claim` and how responses are parsed). The rule engine, approval flow and audit log need no changes.
5. Run with `--dry-run` first.

The mock server can also run over HTTP to test that path: `python -m mock_server.server --http 8765` with `url = "http://127.0.0.1:8765/mcp"`.

## Structure

```
agent/
  ledger.py    ledger data → snapshot per customer
  policy.py    ordered rule list, one action, evidence and "why not"
  explain.py   template explanation, optional Claude explanation with number check
  claims.py    MCP client (stdio/HTTP), tool mapping, Adapter
  audit.py     audit log (JSONL)
  cli.py       run / status / inspect / reset
mock_server/
  server.py    MCP server with create_claim, list_claims, get_claim_status
  store.py     validation (incl. MOD11 check on Norwegian org. numbers), idempotency, simulated status flow
data/          fictional test data + one previously handed-over claim
tests/         rules, server and end-to-end over real MCP stdio
```

## Limitations and next steps

- The status flow in the mock (registered → collection notice → payment demand → outcome) is simplified and not legally precise.
- The rules are reasonable starting values, not calibrated. With real outcome data I would measure which recommendations actually led to payment and tune the thresholds from that.
- Approval happens in the terminal. In a product it would be a queue in the UI, backed by the same log.
- The data source is a JSON file. The next step is to read directly from Tripletex or Fiken.
