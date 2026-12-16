"""Exercise the real MCP transport with an offline LCS request recorder."""

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import Mock

from mcp.client import ClientSession
from mcp.client._memory import InMemoryTransport
from mcp.types import TextContent
import pytest
import requests

from cosmolex_mcp import server
from cosmolex_mcp.client import LCSClient
from cosmolex_mcp.reference import tool_metadata


class OfflineVendor:
    def __init__(self):
        self.requests = []
        self.mutations = []
        self.responses = {}

    def send(self, method, path, params=None, body=None):
        self.requests.append((method, path, params))
        if method not in {"GET", "HEAD"}:
            self.mutations.append((method, path, body))
        key = (path, (params or {}).get("matterId"), (params or {}).get("page"))
        status, payload = self.responses.get(key, (200, {"id": "example", "items": []}))
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(payload).encode()
        return response


@pytest.fixture
def gold_adapter(monkeypatch, tmp_path):
    @asynccontextmanager
    async def factory(contract):
        vendor = OfflineVendor()
        client = object.__new__(LCSClient)
        client._send = vendor.send
        monkeypatch.setattr(server, "_c", lambda: client)
        tools = await server.mcp.list_tools()
        reads = {}
        for tool in tools:
            assert tool.annotations is not None, tool.name
            if tool.annotations.read_only_hint:
                props = tool.input_schema["properties"]
                reads[tool.name] = {
                    key: 7 if props[key]["type"] == "integer" else "example-id"
                    for key in tool.input_schema.get("required", [])
                }
        reads["list_transactions"] = {"matter_id": "example-id"}

        async with InMemoryTransport(server.mcp) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def error_probe(code, marker):
                    statuses = {
                        "AUTH_FAILED": 401,
                        "PERMISSION_DENIED": 403,
                        "NOT_FOUND": 404,
                        "VALIDATION_ERROR": 422,
                        "RATE_LIMITED": 429,
                        "UPSTREAM_ERROR": 503,
                        "UNSUPPORTED": 501,
                    }
                    key = ("matters", None, 1)
                    if code == "TIMEOUT":
                        # Simulate a transport failure below the real HTTP error mapper.
                        client._token_valid = lambda: True
                        client._headers = lambda: {}
                        client.session = Mock()
                        client.session.request.side_effect = requests.Timeout(marker)
                        client._send = LCSClient._send.__get__(client)
                    else:
                        vendor.responses[key] = (
                            statuses[code],
                            {"detail": marker, "code": marker},
                        )
                    try:
                        result = await session.call_tool("list_matters", {})
                        assert result.is_error
                        block = result.content[0]
                        assert isinstance(block, TextContent)
                        return block.text
                    finally:
                        vendor.responses.pop(key, None)
                        client._send = vendor.send

                yield SimpleNamespace(
                    server=server.mcp,
                    client=session,
                    vendor=vendor,
                    mutations=vendor.mutations,
                    metadata={t.name: tool_metadata(t.name) for t in tools},
                    tool_samples=reads,
                    prompt_samples={
                        "matter_billing_review": {"matter_id": "matter-1"},
                        "new_matter_intake": {"client_id": "client-1"},
                        "accounts_receivable_review": {},
                    },
                    error_probe=error_probe,
                    stdio="cosmolex_mcp.server:main",
                    stdio_env={
                        "HOME": str(tmp_path),
                        "USERPROFILE": str(tmp_path),
                        "COSMOLEX_MCP_USE_KEYRING": "0",
                        "COSMOLEX_API_KEY": "synthetic",
                        "COSMOLEX_CLIENT_ID": "synthetic",
                        "COSMOLEX_CLIENT_SECRET": "synthetic",
                    },
                )

    return factory
