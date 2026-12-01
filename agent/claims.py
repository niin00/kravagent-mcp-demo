"""MCP-klient mot kravserveren (mock eller ekte).

Alt som er spesifikt for én server ligger i `ServerConfig` (hvordan koble til,
hva verktøyene heter) og i `Adapter` (hvordan argumenter og svar ser ut).
Når det ekte skjemaet er kjent: kjør `python -m agent inspect` mot serveren,
og juster [tools] i config.toml og eventuelt Adapter-metodene under.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from .ledger import Customer, Invoice

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class ServerConfig:
    transport: str = "stdio"  # "stdio" | "http"
    command: str = "python"
    args: list[str] = field(default_factory=lambda: ["-m", "mock_server.server"])
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    token_env: str | None = None
    tools: dict[str, str] = field(
        default_factory=lambda: {
            "create_claim": "create_claim",
            "list_claims": "list_claims",
            "get_claim_status": "get_claim_status",
        }
    )


class ClaimsToolError(RuntimeError):
    pass


class Adapter:
    """Oversetter mellom agentens modell og serverens verktøyskjema.

    Mock-serverens skjema er en gjetning. Dette er stedet å endre når det
    ekte skjemaet er kjent – resten av agenten trenger ikke røres.
    """

    @staticmethod
    def create_args(inv: Invoice, cust: Customer, creditor: dict[str, Any]) -> dict[str, Any]:
        return {
            "creditor_reference": inv.invoice_no,
            "debtor": {
                "name": cust.name,
                "org_no": cust.org_no,
                "email": cust.email,
                "phone": cust.phone,
                "address": cust.address,
            },
            "principal_amount": inv.amount,
            "currency": "NOK",
            "invoice_date": inv.issue_date.isoformat(),
            "due_date": inv.due_date.isoformat(),
            "description": f"Faktura {inv.invoice_no} fra {creditor.get('name', 'kreditor')}",
        }

    @staticmethod
    def parse_claim(data: dict[str, Any]) -> dict[str, Any]:
        return data

    @staticmethod
    def parse_claim_list(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, dict):
            data = data.get("claims") or data.get("items") or data.get("data") or []
        return list(data)


def _payload(result: Any) -> Any:
    """Henter data fra et CallToolResult: strukturert innhold først, ellers JSON i tekst."""
    text = "".join(getattr(c, "text", "") for c in (result.content or []))
    if result.is_error:
        raise ClaimsToolError(text or "ukjent verktøyfeil")
    structured = result.structured_content
    if structured is not None:
        # MCP pakker ikke-objekt-retur i {"result": ...}
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


class ClaimsGateway:
    def __init__(self, session: ClientSession, cfg: ServerConfig, adapter: type[Adapter] = Adapter):
        self.session = session
        self.cfg = cfg
        self.adapter = adapter
        self.calls: list[dict[str, Any]] = []  # for revisjonsloggen

    async def _call(self, logical: str, args: dict[str, Any]) -> Any:
        name = self.cfg.tools[logical]
        entry: dict[str, Any] = {"tool": name, "arguments": args}
        try:
            result = await self.session.call_tool(name, args)
            entry["result"] = _payload(result)
            return entry["result"]
        except ClaimsToolError as e:
            entry["error"] = str(e)
            raise
        finally:
            self.calls.append(entry)

    async def list_tools(self) -> list[Any]:
        return (await self.session.list_tools()).tools

    async def list_claims(self, status: str | None = None) -> list[dict[str, Any]]:
        args = {"status": status} if status else {}
        return self.adapter.parse_claim_list(await self._call("list_claims", args))

    async def get_claim_status(self, claim_id: str) -> dict[str, Any]:
        return self.adapter.parse_claim(await self._call("get_claim_status", {"claim_id": claim_id}))

    async def create_claim(self, inv: Invoice, cust: Customer, creditor: dict[str, Any]) -> dict[str, Any]:
        args = self.adapter.create_args(inv, cust, creditor)
        return self.adapter.parse_claim(await self._call("create_claim", args))


@asynccontextmanager
async def connect(cfg: ServerConfig, errlog_path: Path | None = None) -> AsyncIterator[ClaimsGateway]:
    if cfg.transport == "stdio":
        command = sys.executable if cfg.command in ("python", "python3") else cfg.command
        params = StdioServerParameters(
            command=command, args=cfg.args, env={**os.environ, **cfg.env}, cwd=str(ROOT)
        )
        errlog_path = errlog_path or ROOT / ".mock_state" / "server.log"
        errlog_path.parent.mkdir(parents=True, exist_ok=True)
        with open(errlog_path, "a", encoding="utf-8") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield ClaimsGateway(session, cfg)
    elif cfg.transport == "http":
        if not cfg.url:
            raise ValueError("server.url må settes for transport = \"http\"")
        headers = {}
        if cfg.token_env:
            token = os.environ.get(cfg.token_env)
            if not token:
                raise ValueError(f"miljøvariabelen {cfg.token_env} er ikke satt")
            headers["Authorization"] = f"Bearer {token}"
        async with create_mcp_http_client(headers=headers) as http:
            async with streamable_http_client(cfg.url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield ClaimsGateway(session, cfg)
    else:
        raise ValueError(f"ukjent transport {cfg.transport!r}")
