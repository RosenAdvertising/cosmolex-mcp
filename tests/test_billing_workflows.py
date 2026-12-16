"""Replay the calls in the billing prompts with small, multi-page LCS results."""

import ast
import asyncio
from decimal import Decimal
import json
import re

import pytest


def billing_pages(vendor):
    """Two matters interleaved in firm lists, with a payment split across both."""

    def pages(path, first, second, matter=None):
        for page, rows in enumerate((first, second), 1):
            vendor.responses[path, matter, page] = (
                200,
                {
                    "page": page,
                    "pageSize": 200,
                    "totalPages": 2,
                    "totalCount": len(first) + len(second),
                    "items": rows,
                },
            )

    for matter, hours in (("east", [1, 2]), ("west", [4, 5])):
        vendor.responses["matters/" + matter, None, None] = (200, {"id": matter})
        pages(
            "time-entries",
            [
                {
                    "id": matter + "-1",
                    "matterId": matter,
                    "hours": hours[0],
                    "billed": False,
                }
            ],
            [
                {
                    "id": matter + "-2",
                    "matterId": matter,
                    "hours": hours[1],
                    "billed": False,
                },
                {"id": matter + "-3", "matterId": matter, "hours": 8, "billed": True},
            ],
            matter,
        )
    pages(
        "expense",
        [{"matterId": "west", "amount": "35.00"}],
        [{"matterId": "east", "amount": "10.50"}],
    )
    pages(
        "invoices",
        [
            {"id": "w1", "matterId": "west", "amount": "600.00", "balance": "500.00"},
            {"id": "e1", "matterId": "east", "amount": "105.50", "balance": "50.00"},
        ],
        [
            {"id": "e2", "matterId": "east", "amount": "70.00", "balance": "0.00"},
            {"id": "w2", "matterId": "west", "amount": "250.00", "balance": "175.00"},
        ],
    )
    pages(
        "payments",
        [
            {
                "id": "split",
                "allocations": [
                    {"invoiceId": "e1", "amount": "55.50"},
                    {"invoiceId": "w1", "amount": "100.00"},
                ],
            }
        ],
        [
            {"id": "pay-2", "allocations": [{"invoiceId": "w2", "amount": "75.00"}]},
            {"id": "pay-3", "allocations": [{"invoiceId": "e2", "amount": "70.00"}]},
            {"id": "unapplied", "amount": "98.00", "allocations": []},
        ],
    )


async def read_workflow(app, name, **inputs):
    response = await app.client.get_prompt(name, inputs)
    prompt = response.messages[0].content.text
    steps, rest = prompt.split("## Coverage")
    invoice_step = next(line for line in steps.splitlines() if "list_invoices(" in line)
    assert "Filter locally" in invoice_step and "matterId" in invoice_step
    assert "no matter filter" in invoice_step
    assert "invoice ID" in steps and "allocation" in steps
    assert "partial" in rest and "totalPages" in rest and "records read" in rest.lower()
    assert "withhold" in rest.lower()
    records = {}
    # Bind the actual prompt examples. An invented server filter must fail even
    # if a future SDK silently ignores unrecognized arguments.
    for call in re.findall(r"\b(?:list|get)_\w+\([^)]*\)", steps):
        node = ast.parse(call, mode="eval").body
        tool = node.func.id
        args = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
        if tool == "get_matter":
            detail = await app.client.call_tool(tool, args)
            assert not detail.is_error
            assert json.loads(detail.content[0].text)["id"] == inputs["matter_id"]
            continue
        expected = {"page": 1, "page_size": 200}
        if tool == "list_time_entries":
            expected["matter_id"] = inputs["matter_id"]
        assert args == expected
        rows = records[tool] = []
        while True:
            result = await app.client.call_tool(tool, args)
            if result.is_error:
                assert result.content[0].text.startswith("UPSTREAM_ERROR:")
                return records, "partial"
            data = json.loads(result.content[0].text)
            assert data["page"] == args["page"]
            rows.extend(data["items"])
            more = data["page"] < data["totalPages"]
            assert data["meta"]["returned"] == len(data["items"])
            assert data["meta"]["has_more"] is more
            if not more:
                assert len(rows) == data["totalCount"]
                break
            args["page"] = data["meta"]["next_page"]
    return records, "complete"


def reconcile(records, coverage, matter=None):
    if coverage == "partial":
        return None
    issued = {
        row["id"]: row
        for row in records["list_invoices"]
        if matter is None or row["matterId"] == matter
    }
    applied = {key: Decimal(0) for key in issued}
    for payment in records["list_payments"]:
        for allocation in payment["allocations"]:
            key = allocation["invoiceId"]
            if key in issued:
                applied[key] += Decimal(allocation["amount"])
    for key, row in issued.items():
        assert Decimal(row["amount"]) - applied[key] == Decimal(row["balance"])
    gross = sum(Decimal(row["amount"]) for row in issued.values())
    paid = sum(applied.values())
    return gross, paid, gross - paid


def test_reconcile_two_matters_and_firm_across_pages(gold_adapter):
    async def run():
        async with gold_adapter({}) as app:
            billing_pages(app.vendor)
            open_amounts = []
            for matter, hours, costs, expected in (
                ("east", 3, "10.50", ("175.50", "125.50", "50.00")),
                ("west", 9, "35.00", ("850.00", "175.00", "675.00")),
            ):
                rows, coverage = await read_workflow(
                    app, "matter_billing_review", matter_id=matter
                )
                assert coverage == "complete"
                times = rows["list_time_entries"]
                assert {r["matterId"] for r in times} == {matter}
                assert sum(r["hours"] for r in times if not r["billed"]) == hours
                assert sum(
                    Decimal(r["amount"])
                    for r in rows["list_expenses"]
                    if r["matterId"] == matter
                ) == Decimal(costs)
                totals = reconcile(rows, coverage, matter)
                assert totals is not None
                assert totals == tuple(map(Decimal, expected))
                open_amounts.append(totals[2])

            rows, coverage = await read_workflow(app, "accounts_receivable_review")
            totals = reconcile(rows, coverage)
            assert totals is not None
            assert totals == (Decimal("1025.50"), Decimal("300.50"), Decimal("725"))
            assert sum(open_amounts) == totals[2]
            for method, path, query in app.vendor.requests:
                assert method == "GET"
                if path in {"invoices", "expense", "payments"}:
                    assert query == {"page": query["page"], "pageSize": 200}
            assert not app.mutations

    asyncio.run(run())


@pytest.mark.parametrize("path", ["time-entries", "invoices", "payments"])
def test_interrupted_review_withholds_balance(gold_adapter, path):
    async def run():
        async with gold_adapter({}) as app:
            billing_pages(app.vendor)
            scope = "east" if path == "time-entries" else None
            app.vendor.responses[path, scope, 2] = (503, {"detail": "synthetic"})
            rows, coverage = await read_workflow(
                app, "matter_billing_review", matter_id="east"
            )
            assert coverage == "partial"
            assert reconcile(rows, coverage, "east") is None
            assert not app.mutations

    asyncio.run(run())
