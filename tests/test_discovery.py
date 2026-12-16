"""CosmoLex-specific discovery, examples, and release metadata checks."""

import ast
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import shlex

import pytest
from mcp.server.mcpserver.exceptions import ResourceError

from cosmolex_mcp import __version__, server
from cosmolex_mcp.client import LCSClient, UnsupportedCapability
from cosmolex_mcp.reference import UNAVAILABLE, writable_schema

try:
    import tomllib
except ImportError:  # Python 3.10, supplied by pytest
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def table(name):
    block = README.split(f"<!-- {name}:start -->")[1].split(f"<!-- {name}:end -->")[0]
    return re.findall(r"^\| `([^`]+)` \| ([^|]+) \|", block, re.MULTILINE)


def test_live_inventory_and_effects():
    tools = asyncio.run(server.mcp.list_tools())
    assert len(tools) == 43
    effects = {}
    for tool in tools:
        schema = tool.input_schema["properties"]
        assert tool.title and all(p.get("description") for p in schema.values())
        assert "confirm" not in schema
        ann = tool.annotations
        assert ann is not None, tool.name
        read = tool.name.startswith(("list_", "get_"))
        delete = tool.name.startswith("delete_")
        post = tool.name in {"create_payment", "create_transaction"}
        assert ann.read_only_hint is read
        assert ann.destructive_hint is (
            delete or post or tool.name.startswith("update_")
        )
        assert ann.idempotent_hint is (not tool.name.startswith("create_"))
        assert ann.open_world_hint is True
        effects[tool.name] = "Read" if read else "Delete" if delete else "Write"
    assert Counter(effects.values()) == {"Read": 21, "Write": 15, "Delete": 7}
    assert sorted(table("tools")) == sorted(effects.items())
    assert set(effects).isdisjoint(UNAVAILABLE)
    assert len(UNAVAILABLE) == 43
    assert "43 live tools** (21 read · 15 write · 7 delete)" in README
    assert "43 unavailable operations" in README
    assert "3 prompts" in README and "6 resources" in README

    prompts = asyncio.run(server.mcp.list_prompts())
    assert sorted(table("prompts")) == sorted(
        (p.name, ", ".join(f"`{a.name}`" for a in p.arguments or []) or "None")
        for p in prompts
    )
    assert all(a.description for p in prompts for a in p.arguments or [])
    resources = asyncio.run(server.mcp.list_resources())
    formats = {"application/json": "JSON", "text/markdown": "Markdown"}
    expected_resources = []
    for resource in resources:
        assert resource.title and resource.description and resource.mime_type
        expected_resources.append((str(resource.uri), formats[resource.mime_type]))
    assert sorted(table("resources")) == sorted(expected_resources)


def test_unavailable_reasons_and_legacy_helpers():
    client = object.__new__(LCSClient)
    safety = server.safety_resource()
    for name, reason in UNAVAILABLE.items():
        row = f"| `{name}` | {reason} |"
        assert row in safety and row in README
        with pytest.raises(UnsupportedCapability):
            getattr(client, name)()


def test_readme_example_replays_through_mcp(gold_adapter):
    call = re.search(r"```python\n(.*?)\n```", README, re.S)
    example = re.search(r"```json\n(.*?)\n```", README, re.S)
    assert call and example
    assert call.end() < example.start()
    assert len(README[: example.end()].split()) <= 150
    node = ast.parse(call[1], mode="eval").body
    assert isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    name = node.func.id
    assert name == "list_time_entries" and not node.args
    args = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
    expected = json.loads(example[1])

    async def run():
        async with gold_adapter({}) as app:
            app.vendor.responses["time-entries", args["matter_id"], 1] = (
                200,
                {
                    "items": [
                        {"id": "entry-1", "matterId": args["matter_id"], "hours": 1.5}
                    ],
                    "page": 1,
                    "pageSize": 25,
                    "totalCount": 1,
                    "totalPages": 1,
                },
            )
            result = await app.client.call_tool(name, args)
            assert not result.is_error
            assert json.loads(result.content[0].text) == expected
            assert not app.mutations

    asyncio.run(run())


def test_resource_caps_and_paging_classes(gold_adapter):
    async def run():
        async with gold_adapter({}) as app:
            capabilities = await app.client.read_resource("cosmolex://capabilities")
            data = json.loads(capabilities.contents[0].text)
            assert data["counts"] == {
                "R": 21,
                "W": 15,
                "D": 7,
                "U": 43,
                "prompts": 3,
                "resources": 6,
            }
            assert not app.vendor.requests
            for name, tool in data["tools"].items():
                paging = tool["pagination"]
                if not name.startswith("list_"):
                    assert paging is None
                    continue
                assert paging["class"] == (
                    "PG-A"
                    if name
                    in {
                        "list_clients",
                        "list_matters",
                        "list_time_entries",
                        "list_transactions",
                    }
                    else "PG-B"
                )
                assert paging["parameters"] == {
                    "page": {"default": 1},
                    "page_size": {"default": 25, "maximum": 200},
                }
            for entity in ("users", "clients"):
                app.vendor.responses[entity, None, 1] = (
                    200,
                    {
                        "items": [{"id": n} for n in range(100)],
                        "totalPages": 2,
                    },
                )
                result = await app.client.read_resource("cosmolex://" + entity)
                page = json.loads(result.contents[0].text)
                assert len(page["items"]) == 100
                assert page["meta"]["next_page"] == 2
                assert app.vendor.requests[-1] == (
                    "GET",
                    entity,
                    {"page": 1, "pageSize": 100},
                )
            assert not app.mutations

    asyncio.run(run())


def test_write_schema_is_local_and_constrained(gold_adapter):
    async def run():
        async with gold_adapter({}) as app:
            for entity in (
                "clients",
                "matters",
                "contacts",
                "time_entries",
                "expenses",
                "invoices",
                "payments",
                "transactions",
            ):
                result = await app.client.read_resource("cosmolex://schema/" + entity)
                assert json.loads(result.contents[0].text)["entity"] == entity
            assert not app.vendor.requests

    asyncio.run(run())
    with pytest.raises(ResourceError):
        writable_schema("unknown")


def test_release_versions_and_client_configurations():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    locked = next(p for p in lock["package"] if p["name"] == project["name"])
    registry = json.loads((ROOT / "server.json").read_text())
    (package,) = registry["packages"]
    assert registry["name"] == "io.github.rosenadvertising/cosmolex-mcp"
    assert package["identifier"] == project["name"]
    assert package["transport"] == {"type": "stdio"}
    assert {
        project["version"],
        locked["version"],
        server.mcp.version,
        __version__,
        package["version"],
        registry["version"],
    } == {"0.4.0"}
    variables = {v["name"] for v in package["environmentVariables"]}
    pattern = r"\b(?:COSMOLEX_\w+|PORT)\b"
    assert variables == set(re.findall(pattern, (ROOT / ".env.example").read_text()))
    assert variables == set(re.findall(pattern, README))
    clients = README.split("## Connect a client")[1].split("## Verify")[0]
    configs = [
        json.loads(c)["mcpServers"]["cosmolex"]
        for c in re.findall(r"```json\n(.*?)\n```", clients, re.S)
    ]
    assert len(configs) == 2
    toml = re.search(r"```toml\n(.*?)\n```", clients, re.S)
    bash = re.search(r"```bash\n(.*?)\n```", clients, re.S)
    assert toml and bash
    assert configs[0] == configs[1] == tomllib.loads(toml[1])["mcp_servers"]["cosmolex"]
    command = shlex.split(bash[1])
    assert command[command.index("--") + 1 :] == [
        configs[0]["command"],
        *configs[0]["args"],
    ]
    assert command[-1] in project["scripts"]
    assert "utm_campaign=cosmolex-mcp" in README.splitlines()[0]
    assert README.splitlines()[-2].startswith(
        "Built and maintained by [Rosen Advertising]"
    )
    assert README.splitlines()[-1].startswith("Ask about hosting with [DataLink]")
    for name in ("LICENSE", "CHANGELOG.md", "SECURITY.md"):
        assert (ROOT / name).is_file()


def test_writes_apply_once_and_reject_reserved_json_fields(gold_adapter):
    async def run():
        async with gold_adapter({}) as app:
            for field in ("id", "self", "matter_id"):
                result = await app.client.call_tool(
                    "update_matter",
                    {
                        "matter_id": "example",
                        "fields_json": json.dumps({field: "other"}),
                    },
                )
                assert result.is_error and "VALIDATION_ERROR" in result.content[0].text
            assert not app.vendor.requests
            for name, arguments in (
                ("create_payment", {"fields_json": '{"amount": "25.00"}'}),
                (
                    "update_matter",
                    {"matter_id": "example", "fields_json": '{"notes": "sample"}'},
                ),
                ("delete_expense", {"expense_id": "sample"}),
            ):
                result = await app.client.call_tool(name, arguments)
                assert not result.is_error
            assert [method for method, _, _ in app.mutations] == [
                "POST",
                "PUT",
                "DELETE",
            ]
            assert app.mutations[1][2]["id"] == "example"
            assert app.mutations[1][2]["notes"] == "sample"

    asyncio.run(run())
