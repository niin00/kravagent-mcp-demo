"""Mock av en kravserver (MCP) med tre verktøy: opprett, list og status.

Etterligner formen på Auduns Claims API / MCP-server slik den er beskrevet
offentlig (opprett krav, list krav, hent status). Verktøynavn og felt er
gjetninger. Agenten snakker med serveren via en mapping i config.toml, så
den kan pekes mot den ekte serveren uten kodeendringer i agentlogikken.

Kjør:
    python -m mock_server.server                 # stdio (standard)
    python -m mock_server.server --http 8765     # streamable HTTP på /mcp
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .store import STATUSES, ClaimError, ClaimStore, StoreConfig

ROOT = Path(__file__).resolve().parent.parent


class Debtor(BaseModel):
    name: str = Field(description="Skyldners navn")
    org_no: str | None = Field(default=None, description="Organisasjonsnummer (9 siffer)")
    email: str | None = None
    phone: str | None = None
    address: str | None = None


def build_server(store: ClaimStore) -> MCPServer:
    mcp = MCPServer(
        "claims-mock",
        instructions=(
            "Mock-kravserver for demo. Opprett et krav først når kreditor har "
            "godkjent overlevering. Kall er idempotente på creditor_reference."
        ),
        version="0.1.0",
    )

    @mcp.tool(description="Opprett et inkassokrav fra en forfalt faktura. Idempotent på creditor_reference.")
    def create_claim(
        creditor_reference: Annotated[str, Field(description="Kreditors fakturanummer")],
        debtor: Debtor,
        principal_amount: Annotated[float, Field(description="Hovedstol i kroner")],
        due_date: Annotated[str, Field(description="Forfallsdato, ÅÅÅÅ-MM-DD")],
        invoice_date: str | None = None,
        currency: str = "NOK",
        description: str = "",
    ) -> dict:
        try:
            return store.create(
                {
                    "creditor_reference": creditor_reference,
                    "debtor": debtor.model_dump(exclude_none=True),
                    "principal_amount": principal_amount,
                    "due_date": due_date,
                    "invoice_date": invoice_date,
                    "currency": currency,
                    "description": description,
                }
            )
        except ClaimError as e:
            raise ToolError(f"Kravet ble avvist: {e}") from e

    @mcp.tool(description=f"List krav, eventuelt filtrert på status ({', '.join(STATUSES)}).")
    def list_claims(status: str | None = None, limit: int = 50) -> dict:
        try:
            return {"claims": store.list(status=status, limit=limit)}
        except ClaimError as e:
            raise ToolError(str(e)) from e

    @mcp.tool(description="Hent status og hendelseslogg for ett krav.")
    def get_claim_status(claim_id: str) -> dict:
        try:
            return store.get(claim_id)
        except ClaimError as e:
            raise ToolError(str(e)) from e

    return mcp


def store_from_env() -> ClaimStore:
    state = Path(os.environ.get("MOCK_STATE_PATH", ROOT / ".mock_state" / "claims.json"))
    seed = Path(os.environ.get("MOCK_SEED_PATH", ROOT / "data" / "seed_claims.json"))
    dps = float(os.environ.get("MOCK_DAYS_PER_SECOND", "0"))
    return ClaimStore(StoreConfig(path=state, days_per_second=dps, seed_path=seed))


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock-kravserver (MCP)")
    parser.add_argument("--http", type=int, metavar="PORT", help="Kjør som streamable HTTP på denne porten")
    args = parser.parse_args()
    server = build_server(store_from_env())
    if args.http:
        server.run("streamable-http", port=args.http)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
