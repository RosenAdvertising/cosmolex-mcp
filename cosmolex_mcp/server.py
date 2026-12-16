#!/usr/bin/env python3
"""CosmoLex MCP server — LCS Integration API tools."""

import asyncio
import json
import logging
import os
from collections import Counter
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import (
    ResourceError,
    ToolError,
    UnexpectedToolError,
)
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BeforeValidator, Field, ValidationError

from cosmolex_mcp import __version__
from cosmolex_mcp.client import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    _HTTP_TIMEOUT,
    AuthorizationRejected,
    AuthorizationTransportFailure,
    InvalidJSONInput,
    InvalidToolArgument,
    InvalidVendorResponse,
    LCSClient,
    MissingConfiguration,
    PermissionDenied,
    RateLimited,
    RecordNotFound,
    SafeToolFailure,
    TransactionScopeRequired,
    TransportFailure,
    UnsupportedCapability,
    VendorHTTPFailure,
)
from cosmolex_mcp.reference import (
    LISTS,
    LOOKUPS,
    RESOURCE_LIMIT,
    UNAVAILABLE,
    tool_metadata,
    writable_schema,
)

logger = logging.getLogger(__name__)

STREAMABLE_HTTP_TRANSPORT = "streamable-http"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _reject_boolean_path_id(value):
    """Reject booleans before integer coercion; preserve all other SDK inputs."""
    if isinstance(value, bool):
        raise ValueError("Use an integer identifier, not a boolean.")
    return value


# A before-validator preserves the existing integer JSON schema and coercions.
PathId = Annotated[int, BeforeValidator(_reject_boolean_path_id)]

PageNumber = Annotated[
    int,
    Field(ge=1, description="One-based vendor API page number."),
]
PageSize = Annotated[
    int,
    Field(
        ge=1,
        le=MAX_PAGE_SIZE,
        description=f"Rows per page. Default {DEFAULT_PAGE_SIZE}, maximum {MAX_PAGE_SIZE}.",
    ),
]


MatterId = Annotated[str, Field(description="Matter GUID from list_matters.")]
OptionalMatterId = Annotated[
    str | None, Field(description="Matter GUID from list_matters.")
]
ClientId = Annotated[str, Field(description="Client GUID from list_clients.")]
OptionalClientId = Annotated[
    str | None, Field(description="Client GUID from list_clients.")
]
ContactId = Annotated[str, Field(description="Contact GUID from list_contacts.")]
TimeEntryId = Annotated[
    str, Field(description="Time entry GUID from list_time_entries.")
]
ExpenseId = Annotated[str, Field(description="Expense GUID from list_expenses.")]
InvoiceId = Annotated[str, Field(description="Invoice GUID from list_invoices.")]
TransactionId = Annotated[
    str, Field(description="Transaction GUID from list_transactions.")
]
FieldsJSON = Annotated[
    str,
    Field(description="JSON object encoded as a string, using CosmoLex field names."),
]

READ = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
CREATE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
FINANCIAL_POST = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)
OVERWRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=True,
)
DELETE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=True,
)


class SafeErrorMCPServer(MCPServer):
    """Keep MCP results actionable without logging exception content."""

    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except Exception as exc:
            if isinstance(exc, MCPError):
                raise
            failure = _find_safe_failure(exc)
            if failure is not None:
                message = _safe_failure_message(name, failure)
                logger.info("tool_call_rejected reason=%s", failure.reason)
            elif isinstance(exc, ToolError) and not isinstance(
                exc, UnexpectedToolError
            ):
                if isinstance(exc.__cause__, ValidationError):
                    message = _schema_error_message(name, exc.__cause__)
                    logger.info("tool_call_rejected reason=invalid_schema_arguments")
                elif exc.__cause__ is None and str(exc).startswith("Unknown tool:"):
                    message = (
                        "UNSUPPORTED: Unknown tool. Check cosmolex://reference/safety "
                        "for alternatives."
                    )
                    logger.info("tool_call_rejected reason=unknown_tool")
                else:
                    message = "VALIDATION_ERROR: Invalid tool arguments. Check the tool schema."
                    logger.info("tool_call_rejected reason=tool_error")
            else:
                # Match SDK's masked client text; never format/log exception or cause.
                message = f"Error executing tool {name}"
                logger.error("tool_call_failed reason=unexpected_exception")
            return CallToolResult(
                content=[TextContent(type="text", text=message)], is_error=True
            )


def _find_safe_failure(exc: BaseException) -> SafeToolFailure | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while (
        isinstance(current, ToolError)
        and not isinstance(current, UnexpectedToolError)
        and id(current) not in seen
    ):
        if isinstance(current, SafeToolFailure):
            return current
        seen.add(id(current))
        current = current.__cause__
    return None


def _safe_failure_message(tool_name: str, failure: SafeToolFailure) -> str:
    """Map typed failures to recovery steps without reflecting exception text."""
    if isinstance(failure, PermissionDenied):
        return "PERMISSION_DENIED: CosmoLex access denied. Check the account role and OAuth permissions."
    if isinstance(failure, (AuthorizationRejected, MissingConfiguration)):
        return "AUTH_FAILED: CosmoLex authorization is missing or expired. Re-run cosmolex-mcp-setup to reconnect."
    if isinstance(failure, RateLimited):
        wait = (
            "a short pause"
            if failure.retry_after is None
            else f"{failure.retry_after} seconds"
        )
        return f"RATE_LIMITED: CosmoLex rate limit reached without retry. Retry after {wait}."
    if isinstance(failure, RecordNotFound):
        lookup = LOOKUPS[tool_name]
        return f"NOT_FOUND: CosmoLex record was not found. Check the identifier with {lookup}."
    if isinstance(failure, InvalidJSONInput):
        return "VALIDATION_ERROR: Invalid fields_json. Supply a JSON object encoded as a string."
    if isinstance(failure, TransactionScopeRequired):
        return (
            "VALIDATION_ERROR: Missing transaction scope. Supply matter_id or bank_id."
        )
    if isinstance(failure, InvalidToolArgument):
        field = "fields_json" if failure.argument == "fields" else failure.argument
        return f"VALIDATION_ERROR: Invalid {field}. Supply {failure.expected}."
    if isinstance(failure, UnsupportedCapability):
        return "UNSUPPORTED: CosmoLex does not expose this operation. Check cosmolex://reference/safety for alternatives."
    if isinstance(failure, TransportFailure):
        if isinstance(failure, AuthorizationTransportFailure):
            return "TIMEOUT: CosmoLex authorization request outcome is unknown. Check whether authorization completed before retrying."
        if tool_name.startswith(("get_", "list_")):
            return "TIMEOUT: CosmoLex request did not complete. Check connectivity and retry."
        return "TIMEOUT: CosmoLex request outcome is unknown. Check whether the operation completed in CosmoLex before retrying."
    if isinstance(failure, VendorHTTPFailure):
        if failure.status in (400, 422):
            field = (
                "fields_json"
                if tool_name.startswith(("create_", "update_"))
                else "arguments"
            )
            return f"VALIDATION_ERROR: CosmoLex rejected the {field}. Check the request against the schema."
        return f"UPSTREAM_ERROR: CosmoLex returned HTTP {failure.status} ({failure.vendor_reason}). Check the result in CosmoLex before retrying."
    if isinstance(failure, InvalidVendorResponse):
        return "UPSTREAM_ERROR: CosmoLex returned an unreadable response. Check the result in CosmoLex before retrying."
    return "UPSTREAM_ERROR: CosmoLex request failed. Check the result in CosmoLex before retrying."


def _schema_error_message(tool_name: str, error: ValidationError) -> str:
    paths = sorted(
        {str(item["loc"][0]) if item["loc"] else "arguments" for item in error.errors()}
    )
    tool = next(
        (
            candidate
            for candidate in mcp._tool_manager.list_tools()
            if candidate.name == tool_name
        ),
        None,
    )
    properties = tool.parameters.get("properties", {}) if tool else {}
    paths = [field if field in properties else "arguments" for field in paths]
    details = ", ".join(
        f"{field} (expected {_expected_schema_shape(field, properties)})"
        for field in paths
    )
    return f"VALIDATION_ERROR: Invalid arguments. Check {details}."


def _resource_json(tool_name, read):
    try:
        return json.dumps(read(), indent=2)
    except SafeToolFailure as exc:
        raise ResourceError(_safe_failure_message(tool_name, exc)) from None
    except Exception:
        logger.error("resource_read_failed reason=unexpected_exception")
        raise ResourceError(
            "UPSTREAM_ERROR: CosmoLex resource could not be read. Try again later."
        ) from None


def _expected_schema_shape(field: str, properties: dict) -> str:
    schema = properties.get(field, {})
    if "anyOf" in schema:
        return " or ".join(
            _expected_schema_shape(field, {field: option}) for option in schema["anyOf"]
        )
    kind = schema.get("type")
    if kind == "null":
        return "null"
    if kind == "integer":
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if minimum is not None and maximum is not None:
            return f"an integer from {minimum} to {maximum}"
        if minimum is not None:
            return f"an integer greater than or equal to {minimum}"
        if maximum is not None:
            return f"an integer less than or equal to {maximum}"
        return "an integer"
    if kind == "string":
        return "a string"
    if kind == "boolean":
        return "a boolean"
    if kind == "array":
        return "an array"
    if kind == "object":
        return "an object"
    return "the declared input shape"


mcp = SafeErrorMCPServer(
    "cosmolex",
    title="CosmoLex",
    version=__version__,
    instructions=f"""CosmoLex legal practice management via ProfitSolv LCS. Read, create, update and delete matters, clients, contacts, time entries, expenses, invoices and transactions. List and record payments. Read users, text shortcuts and billing codes. List documents only. Tasks, calendar, timers and trust accounting are unavailable. Read each page through totalPages or label figures partial.

Workflow order matters. Resolve a client with list_clients, find its matters with list_matters and check the ID with get_matter before using list_time_entries. Use list_transactions only with matter_id or a bank_id from CosmoLex.

The users and clients resources show up to {RESOURCE_LIMIT} records each. For lists, start at page 1. Keep filters and page_size fixed (default {DEFAULT_PAGE_SIZE}, maximum {MAX_PAGE_SIZE}). Increment page through totalPages. If absent, follow meta.next_page or stop at a short page. Stop on repeated pages, errors, truncation or gaps and report partial coverage. Filter invoices, payments, expenses, contacts, documents, users and text shortcuts locally. Match invoice matterId and apply payments by invoice ID. State records read before reporting totals.

Writes take effect immediately. Check IDs and fields_json against the requested change. Updates merge fields into the current record. Deletes remove records. Financial posts can duplicate charges. Host settings and vendor permissions govern access.

Requests time out after {_HTTP_TIMEOUT} seconds. An authorization rejection on a data request triggers one token refresh and retry on HTTP 401. No other automatic retries or rate-limit waits. For AUTH_FAILED reconnect, for PERMISSION_DENIED check access, for NOT_FOUND look up the ID, and for VALIDATION_ERROR correct the input. For RATE_LIMITED wait as directed. For TIMEOUT or UPSTREAM_ERROR verify the outcome before repeating a change. For UNSUPPORTED use the web app.

See cosmolex://capabilities for discovery, cosmolex://guide/workflows for billing and intake, and cosmolex://reference/safety for access, errors and unavailable operations.""",
)


def _c():
    return LCSClient()


def _fields(fields_json: str, *, target: str | None = None) -> dict:
    try:
        fields = json.loads(fields_json)
    except json.JSONDecodeError as e:
        logger.warning("tool_input_rejected reason=invalid_fields_json")
        raise InvalidJSONInput("fields_json must be a JSON object") from e
    if not isinstance(fields, dict):
        logger.warning("tool_input_rejected reason=fields_json_not_object")
        raise InvalidJSONInput("fields_json must be a JSON object")
    # Avoid replacing a record ID during a merge or colliding with Python
    # method arguments. Vendor relationship keys such as matterId stay valid.
    if "self" in fields or (target and ("id" in fields or target in fields)):
        raise InvalidToolArgument(
            "fields_json", "vendor fields without reserved identifiers"
        )
    return fields


# ── Matters ────────────────────────────────────────────────────────────────────


@mcp.tool(title="List matters", annotations=READ)
def list_matters(
    page: PageNumber = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
    client_id: OptionalClientId = None,
    matter_name: Annotated[
        str | None, Field(description="Matter name to match.")
    ] = None,
) -> str:
    """Return one page of matters filtered by client_id or matter_name."""
    return json.dumps(
        _c().list_matters(
            page=page,
            page_size=page_size,
            client_id=client_id,
            matter_name=matter_name,
        ),
        indent=2,
    )


@mcp.tool(title="Get matter", annotations=READ)
def get_matter(matter_id: MatterId) -> str:
    """Get a matter by ID (GUID)."""
    return json.dumps(_c().get_matter(matter_id), indent=2)


@mcp.tool(title="Create matter", annotations=CREATE)
def create_matter(fields_json: FieldsJSON) -> str:
    """Create a matter and return the saved record. Supply clientId in fields_json.
    Optional fields include billingMethod, dateOpened (YYYY-MM-DD), matterOwnerId,
    areaOfLawId, matterName, matterFileNumber, notes and matterTypeId."""
    return json.dumps(_c().create_matter(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update matter", annotations=OVERWRITE)
def update_matter(matter_id: MatterId, fields_json: FieldsJSON) -> str:
    """Update a matter by ID (GUID). Supply changes in fields_json."""
    return json.dumps(
        _c().update_matter(matter_id, **_fields(fields_json, target="matter_id")),
        indent=2,
    )


@mcp.tool(title="Delete matter", annotations=DELETE)
def delete_matter(matter_id: MatterId) -> str:
    """Delete a matter by ID (GUID)."""
    return json.dumps(_c().delete_matter(matter_id), indent=2)


# ── Clients ────────────────────────────────────────────────────────────────────


@mcp.tool(title="List clients", annotations=READ)
def list_clients(
    page: PageNumber = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
    name: Annotated[str | None, Field(description="Client name to match.")] = None,
    display_name: Annotated[
        str | None, Field(description="Client display name to match.")
    ] = None,
) -> str:
    """Return one page of clients filtered by name or display_name."""
    return json.dumps(
        _c().list_clients(
            page=page,
            page_size=page_size,
            name=name,
            display_name=display_name,
        ),
        indent=2,
    )


@mcp.tool(title="Get client", annotations=READ)
def get_client(client_id: ClientId) -> str:
    """Get a client by ID (GUID)."""
    return json.dumps(_c().get_client(client_id), indent=2)


@mcp.tool(title="Create client", annotations=CREATE)
def create_client(fields_json: FieldsJSON) -> str:
    """Create a client and return the saved record. Supply name in fields_json.
    Optional fields include displayName, contactSalutation, contactTitle, entityName,
    address1, clientAsEntity, email, secondaryEmail and cellPhoneNumber."""
    return json.dumps(_c().create_client(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update client", annotations=OVERWRITE)
def update_client(client_id: ClientId, fields_json: FieldsJSON) -> str:
    """Update a client by ID (GUID). Supply changes in fields_json."""
    return json.dumps(
        _c().update_client(client_id, **_fields(fields_json, target="client_id")),
        indent=2,
    )


@mcp.tool(title="Delete client", annotations=DELETE)
def delete_client(client_id: ClientId) -> str:
    """Delete a client by ID (GUID)."""
    return json.dumps(_c().delete_client(client_id), indent=2)


# ── Contacts ───────────────────────────────────────────────────────────────────


@mcp.tool(title="List contacts", annotations=READ)
def list_contacts(page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> str:
    """Return one page of firm contacts. Filter locally."""
    return json.dumps(_c().list_contacts(page=page, page_size=page_size), indent=2)


@mcp.tool(title="Get contact", annotations=READ)
def get_contact(contact_id: ContactId) -> str:
    """Get a contact by ID (GUID)."""
    return json.dumps(_c().get_contact(contact_id), indent=2)


@mcp.tool(title="Create contact", annotations=CREATE)
def create_contact(fields_json: FieldsJSON) -> str:
    """Create a contact. Supply contact details in fields_json."""
    return json.dumps(_c().create_contact(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update contact", annotations=OVERWRITE)
def update_contact(contact_id: ContactId, fields_json: FieldsJSON) -> str:
    """Update a contact by ID (GUID)."""
    return json.dumps(
        _c().update_contact(contact_id, **_fields(fields_json, target="contact_id")),
        indent=2,
    )


@mcp.tool(title="Delete contact", annotations=DELETE)
def delete_contact(contact_id: ContactId) -> str:
    """Delete a contact by ID (GUID)."""
    return json.dumps(_c().delete_contact(contact_id), indent=2)


# ── Time Entries ───────────────────────────────────────────────────────────────


@mcp.tool(title="List time entries", annotations=READ)
def list_time_entries(
    matter_id: OptionalMatterId = None,
    page: PageNumber = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> str:
    """Return one page of time entries, optionally scoped by matter_id. Filter dates and billing status locally."""
    return json.dumps(
        _c().list_time_entries(
            matter_id=matter_id,
            page=page,
            page_size=page_size,
        ),
        indent=2,
    )


@mcp.tool(title="Get time entry", annotations=READ)
def get_time_entry(time_entry_id: TimeEntryId) -> str:
    """Get a time entry by ID (GUID)."""
    return json.dumps(_c().get_time_entry(time_entry_id), indent=2)


@mcp.tool(title="Create time entry", annotations=CREATE)
def create_time_entry(fields_json: FieldsJSON) -> str:
    """Create a time entry. Supply matterId in fields_json."""
    return json.dumps(_c().create_time_entry(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update time entry", annotations=OVERWRITE)
def update_time_entry(time_entry_id: TimeEntryId, fields_json: FieldsJSON) -> str:
    """Update a time entry by ID (GUID)."""
    return json.dumps(
        _c().update_time_entry(
            time_entry_id, **_fields(fields_json, target="time_entry_id")
        ),
        indent=2,
    )


@mcp.tool(title="Delete time entry", annotations=DELETE)
def delete_time_entry(time_entry_id: TimeEntryId) -> str:
    """Delete a time entry by ID (GUID)."""
    return json.dumps(_c().delete_time_entry(time_entry_id), indent=2)


# ── Expenses ───────────────────────────────────────────────────────────────────


@mcp.tool(title="List expenses", annotations=READ)
def list_expenses(page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> str:
    """Return one page of firm expenses. Filter locally by matterId."""
    return json.dumps(
        _c().list_expenses(page=page, page_size=page_size),
        indent=2,
    )


@mcp.tool(title="Get expense", annotations=READ)
def get_expense(expense_id: ExpenseId) -> str:
    """Get an expense card by ID (GUID)."""
    return json.dumps(_c().get_expense(expense_id), indent=2)


@mcp.tool(title="Create expense", annotations=CREATE)
def create_expense(fields_json: FieldsJSON) -> str:
    """Create an expense card. Supply matterId in fields_json."""
    return json.dumps(_c().create_expense(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update expense", annotations=OVERWRITE)
def update_expense(expense_id: ExpenseId, fields_json: FieldsJSON) -> str:
    """Update an expense card by ID (GUID)."""
    return json.dumps(
        _c().update_expense(expense_id, **_fields(fields_json, target="expense_id")),
        indent=2,
    )


@mcp.tool(title="Delete expense", annotations=DELETE)
def delete_expense(expense_id: ExpenseId) -> str:
    """Delete an expense card by ID (GUID)."""
    return json.dumps(_c().delete_expense(expense_id), indent=2)


# ── Invoices ───────────────────────────────────────────────────────────────────


@mcp.tool(title="List invoices", annotations=READ)
def list_invoices(page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> str:
    """Return one page of firm invoices. There is no matter filter. Filter locally by matterId."""
    return json.dumps(_c().list_invoices(page=page, page_size=page_size), indent=2)


@mcp.tool(title="Get invoice", annotations=READ)
def get_invoice(invoice_id: InvoiceId) -> str:
    """Get an invoice by ID (GUID)."""
    return json.dumps(_c().get_invoice(invoice_id), indent=2)


@mcp.tool(title="Create invoice", annotations=CREATE)
def create_invoice(fields_json: FieldsJSON) -> str:
    """Create an invoice and return the vendor response. Verify the invoice body before posting."""
    return json.dumps(_c().create_invoice(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update invoice", annotations=OVERWRITE)
def update_invoice(invoice_id: InvoiceId, fields_json: FieldsJSON) -> str:
    """Update an invoice by ID (GUID)."""
    return json.dumps(
        _c().update_invoice(invoice_id, **_fields(fields_json, target="invoice_id")),
        indent=2,
    )


@mcp.tool(title="Delete invoice", annotations=DELETE)
def delete_invoice(invoice_id: InvoiceId) -> str:
    """Delete an invoice by ID (GUID)."""
    return json.dumps(_c().delete_invoice(invoice_id), indent=2)


# ── Payments ───────────────────────────────────────────────────────────────────


@mcp.tool(title="List payments", annotations=READ)
def list_payments(page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> str:
    """Return one page of firm payments. Match allocations to invoices locally."""
    return json.dumps(_c().list_payments(page=page, page_size=page_size), indent=2)


@mcp.tool(title="Create payment", annotations=FINANCIAL_POST)
def create_payment(fields_json: FieldsJSON) -> str:
    """Post an invoice payment and return the vendor response. Repeating this call can duplicate the payment."""
    return json.dumps(_c().create_payment(**_fields(fields_json)), indent=2)


# ── Transactions ───────────────────────────────────────────────────────────────


@mcp.tool(title="List transactions", annotations=READ)
def list_transactions(
    matter_id: OptionalMatterId = None,
    bank_id: Annotated[
        str | None, Field(description="Bank ID from the CosmoLex web app.")
    ] = None,
    page: PageNumber = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> str:
    """Return one page of bank transactions for a matter_id or bank_id.

    The LCS /v1 transactions endpoint has no firm-wide listing — pass either a
    matter_id (GUID) or a bank_id. /v1 exposes no bank enumeration, so a bank_id must
    come from the CosmoLex UI."""
    return json.dumps(
        _c().list_transactions(
            matter_id=matter_id, bank_id=bank_id, page=page, page_size=page_size
        ),
        indent=2,
    )


@mcp.tool(title="Get transaction", annotations=READ)
def get_transaction(transaction_id: TransactionId) -> str:
    """Get a transaction by ID (GUID)."""
    return json.dumps(_c().get_transaction(transaction_id), indent=2)


@mcp.tool(title="Create transaction", annotations=FINANCIAL_POST)
def create_transaction(fields_json: FieldsJSON) -> str:
    """Post a bank transaction and return the vendor response. Supply bankId from CosmoLex. Avoid duplicate posts."""
    return json.dumps(_c().create_transaction(**_fields(fields_json)), indent=2)


@mcp.tool(title="Update transaction", annotations=OVERWRITE)
def update_transaction(transaction_id: TransactionId, fields_json: FieldsJSON) -> str:
    """Update a transaction by ID (GUID)."""
    return json.dumps(
        _c().update_transaction(
            transaction_id, **_fields(fields_json, target="transaction_id")
        ),
        indent=2,
    )


@mcp.tool(title="Delete transaction", annotations=DELETE)
def delete_transaction(transaction_id: TransactionId) -> str:
    """Delete a transaction by ID (GUID)."""
    return json.dumps(_c().delete_transaction(transaction_id), indent=2)


# ── Documents ──────────────────────────────────────────────────────────────────


@mcp.tool(title="List documents", annotations=READ)
def list_documents(
    page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE
) -> str:
    """Return one page of document metadata. Filter locally. A full page may have unknown coverage."""
    return json.dumps(_c().list_documents(page=page, page_size=page_size), indent=2)


# ── Users / Timekeepers ────────────────────────────────────────────────────────


@mcp.tool(title="List users", annotations=READ)
def list_users(page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> str:
    """Return one page of users and timekeepers. Filter status locally."""
    return json.dumps(_c().list_users(page=page, page_size=page_size), indent=2)


@mcp.tool(title="Get user", annotations=READ)
def get_user(
    user_id: Annotated[PathId, Field(description="Numeric user ID from list_users.")],
) -> str:
    """Get a firm user by numeric ID."""
    return json.dumps(_c().get_user(user_id), indent=2)


# ── Text Shortcuts ─────────────────────────────────────────────────────────────


@mcp.tool(title="List text shortcuts", annotations=READ)
def list_text_shortcuts(
    page: PageNumber = 1, page_size: PageSize = DEFAULT_PAGE_SIZE
) -> str:
    """Return one page of text shortcuts if authorized. Filter locally."""
    return json.dumps(
        _c().list_text_shortcuts(page=page, page_size=page_size), indent=2
    )


@mcp.tool(title="Get text shortcut", annotations=READ)
def get_text_shortcut(
    shortcut_id: Annotated[
        PathId, Field(description="Numeric shortcut ID from list_text_shortcuts.")
    ],
) -> str:
    """Return a text shortcut by numeric ID if authorized."""
    return json.dumps(_c().get_text_shortcut(shortcut_id), indent=2)


# ── Codes ──────────────────────────────────────────────────────────────────────


@mcp.tool(title="Get matter billing codes", annotations=READ)
def get_codes(matter_id: MatterId) -> str:
    """Return combined UTBMS billing codes for the specified matter."""
    return json.dumps(_c().get_codes(matter_id), indent=2)


# Resources


@mcp.resource(
    "cosmolex://users",
    name="users",
    title="Firm users",
    mime_type="application/json",
    description=f"Firm users and timekeepers, first page, up to {RESOURCE_LIMIT} across statuses.",
)
def users_resource() -> str:
    return _resource_json(
        "list_users", lambda: _c().list_users(page=1, page_size=RESOURCE_LIMIT)
    )


@mcp.resource(
    "cosmolex://clients",
    name="clients",
    title="Firm clients",
    mime_type="application/json",
    description=f"Clients, first page, up to {RESOURCE_LIMIT} across statuses.",
)
def clients_resource() -> str:
    return _resource_json(
        "list_clients", lambda: _c().list_clients(page=1, page_size=RESOURCE_LIMIT)
    )


@mcp.resource(
    "cosmolex://capabilities",
    name="capabilities",
    title="Server capabilities",
    mime_type="application/json",
)
async def capabilities_resource() -> str:
    """Live tools, effects, paging, prompts, resource URIs and unavailable operations."""
    tools = {}
    counts = Counter()
    for tool in await mcp.list_tools():
        if tool.annotations is None:
            raise ResourceError("Missing tool annotations.")
        if tool.annotations.read_only_hint:
            effect = "R"
        elif tool.name.startswith("delete_"):
            effect = "D"
        else:
            effect = "W"
        tools[tool.name] = {"class": effect, **tool_metadata(tool.name)}
        counts[effect] += 1
    prompts = {
        prompt.name: [arg.name for arg in prompt.arguments or []]
        for prompt in await mcp.list_prompts()
    }
    resources = sorted(str(item.uri) for item in await mcp.list_resources())
    return json.dumps(
        {
            "name": mcp.name,
            "version": mcp.version,
            "counts": {
                **{key: counts[key] for key in "RWD"},
                "U": len(UNAVAILABLE),
                "prompts": len(prompts),
                "resources": len(resources),
            },
            "tools": tools,
            "prompts": prompts,
            "resources": resources,
            "unavailable": sorted(UNAVAILABLE),
        }
    )


@mcp.resource(
    "cosmolex://guide/workflows",
    name="workflows",
    title="CosmoLex workflows",
    mime_type="text/markdown",
)
def workflow_guide() -> str:
    """Look up IDs, page through records, reconcile bills and open matters."""
    filters = "\n".join(
        f"| `{name}` | {remote or 'None'} | {local} |"
        for name, (_, remote, local) in LISTS.items()
    )
    return f"""# Reading records
Take IDs from the matching list. Use GUIDs for clients, matters, contacts,
time entries, expenses, invoices and transactions. User and shortcut IDs are numeric.
Get a bank ID from CosmoLex. A transaction query needs a bank or matter ID.

| List | Server filters | Filter locally |
|---|---|---|
{filters}

Start with page=1 and keep filters and page_size fixed. The default is {DEFAULT_PAGE_SIZE},
maximum {MAX_PAGE_SIZE}. Increment page through totalPages even if a page is short.
When totalPages is absent, follow meta.next_page or continue to a short page.
A full document page can have unknown coverage. Stop if results repeat or
meta.truncated is true. Report records read and partial coverage on any gap,
error or early stop. The users and clients resources return up to {RESOURCE_LIMIT} rows each.

Use YYYY-MM-DD for dates. Establish the firm's time zone and as-of date first.
Use decimal amounts, separate currencies and keep missing amounts unknown.

## Find a matter
Start with list_clients(name=<name>, page=1, page_size=25). Check the client ID,
then list_matters(client_id=<id>, page=1, page_size=25). Resolve ambiguous names
before reading get_matter(matter_id=<id>).

## Reconcile billing
For each matter, page list_time_entries(matter_id=<id>, page=1, page_size=200).
Filter list_expenses(page=1, page_size=200) and list_invoices(page=1, page_size=200)
locally by matterId. Join list_payments(page=1, page_size=200) by invoice ID.
Count only each invoice's allocation once. Keep unbilled time and expenses
separate from receivables. Compare the net amount with the reported balance.
If any source is partial, withhold the final balance.

## Open a matter
Verify get_client(client_id=<id>) and check for an existing matter first.
Check the clientId, name and billing terms with the user before
create_matter(fields_json=<json>). Read the returned ID with get_matter(matter_id=<id>).
For known write fields, replace the entity in cosmolex://schema/{{entity}} with
matters, clients, contacts, time_entries, expenses, invoices, payments or transactions.
"""


@mcp.resource(
    "cosmolex://reference/safety",
    name="safety",
    title="Access and safety",
    mime_type="text/markdown",
)
def safety_resource() -> str:
    """Permissions, data handling, recovery and alternatives for unavailable operations."""
    return f"""# Access and changes
Run cosmolex-mcp-setup for scoped OAuth. The integration uses COSMOLEX_API_KEY,
COSMOLEX_CLIENT_ID and COSMOLEX_CLIENT_SECRET. Use the OS keyring or a private
.env file. Keep cached tokens private. The OAuth grant and firm role must
allow the requested read or change. Text shortcuts may require additional access.
Treat matter and billing data as sensitive and potentially subject to attorney-client
privilege. Share only the necessary records. Application logs use reason codes
and HTTP status, omitting vendor bodies, credentials and record details.

Check the target ID before a change. Creates can duplicate records, updates
overwrite fields, and deletes remove records. Payments and bank transactions
can affect balances immediately. Client approval settings and vendor permissions apply.
The standard tool hints describe effects and do not enforce permissions.

## Recovery
Each request has a {_HTTP_TIMEOUT}-second timeout. On HTTP 401 the server refreshes
and retries once. There are no other automatic retries or waits.
- AUTH_FAILED — reconnect with cosmolex-mcp-setup.
- PERMISSION_DENIED — check the account role and integration grant.
- NOT_FOUND — look up the ID again in the matching list.
- VALIDATION_ERROR — check the named field and the JSON object.
- RATE_LIMITED — wait for the indicated delay or pause before retrying.
- UPSTREAM_ERROR — verify the result in CosmoLex before retrying.
- TIMEOUT — retry reads after checking connectivity. Verify writes first.
- UNSUPPORTED — use the nearest alternative below.

## Unavailable operations
ProfitSolv LCS /v1 omits the following operations. Tasks, timers, calendars
and trust accounting also have no tools. Use CosmoLex directly for those features.

| Operation | Reason and alternative |
|---|---|
""" + "\n".join(
        f"| `{name}` | {reason} |" for name, reason in sorted(UNAVAILABLE.items())
    )


@mcp.resource(
    "cosmolex://security-notes",
    name="security-notes",
    title="Security notes",
    mime_type="text/markdown",
)
def security_notes_resource() -> str:
    """Compatibility alias for the safety reference."""
    return safety_resource()


mcp.resource(
    "cosmolex://schema/{entity}",
    name="schema",
    title="Write field reference",
    description="Known fields and ID formats for a writable entity.",
    mime_type="application/json",
)(writable_schema)


# Prompts


@mcp.prompt()
def matter_billing_review(matter_id: MatterId) -> str:
    """Reconcile unbilled work, invoices and allocated payments for a matter."""
    target = json.dumps(matter_id)
    return f"""## Goal
Prepare a billing review for the selected matter as of the requested date.

## Steps
1. Call get_matter(matter_id={target}) to verify the matter, billing method and owner.
2. Call list_time_entries(matter_id={target}, page=1, page_size=200). Filter locally by billing status and date. Sum unbilled hours and known values.
3. Call list_expenses(page=1, page_size=200). Filter firm expenses locally by matterId and separate unbilled costs.
4. Call list_invoices(page=1, page_size=200). Invoices have no matter filter. Filter locally by matterId before grouping by invoice ID and status.
5. Call list_payments(page=1, page_size=200). Join allocations to the selected invoice IDs locally, including partial payments. Exclude other matters and report unmatched payments separately.
6. Compute locally by currency. Deduct applied amounts once from issued invoice totals, account for known credits and compare with reported balances. Keep drafts and unbilled work separate. Flag differences and overdue amounts.

## Coverage
For each list keep page_size=200 and the same filters. Increment page through totalPages even on a short page. Without totalPages continue to a short page. State records read before filtering and matched counts. Report partial coverage for errors, repeated pages, truncation or early stops.

## Output
Matter | Unbilled hours and value | Expenses | Issued invoices | Applied payments | Open amount | Exceptions
Records read by source / Coverage complete or partial

## Limits
Do not subtract payments from a net balance. Label incomplete subtotals partial and withhold the final balance. State if expenses were not reviewed. Never infer missing rates or allocations."""


@mcp.prompt()
def new_matter_intake(client_id: ClientId = "") -> str:
    """Check an existing client, open a requested matter and verify the saved record."""
    target = json.dumps(client_id) if client_id else "<resolved_id>"
    return f"""## Goal
Open one matter for the intended existing client without duplicating a record.

## Steps
1. If only a name is known, call list_clients(name=<name>, page=1, page_size=25) and resolve any ambiguity with the user. Verify get_client(client_id={target}).
2. Ask the user for the matter name, billing method and any firm-required details. Review the planned changes with them.
3. Call list_matters(client_id={target}, page=1, page_size=25) to check for duplicates. Stop if a match is uncertain.
4. Call create_matter(fields_json=<json>) once with a JSON string containing the verified clientId, matterName and agreed billing fields. This creates a live record.
5. Call get_matter(matter_id=<returned_id>) to verify the new matter.

## Coverage
Keep page_size=25 and the same filters. Increment page through totalPages or, if absent, to a short page. For gaps, truncation or errors report partial coverage and stop before creating.

## Output
Client | Matter ID | Name | Billing terms | Verification
Records read / Coverage complete or partial

## Limits
Use the resolved client ID throughout. Never guess billing terms. If a write times out, check for a saved matter before trying again."""


@mcp.prompt()
def accounts_receivable_review() -> str:
    """Reconcile issued invoices with payments and age outstanding amounts by matter."""
    return """## Goal
Prepare firm receivables by matter and currency as of an agreed date.

## Steps
1. Ask the user for the cutoff date and firm time zone.
2. Call list_invoices(page=1, page_size=200). There is no matter filter. Filter locally by issue date and status, group by matterId and retain each invoice ID. Separate drafts and voids.
3. Call list_payments(page=1, page_size=200). Match allocations through the cutoff to invoice IDs locally. Count each allocation once, including split and partial payments. Show the last 30 days of payments separately.
4. Compute locally for each invoice. Subtract applied payments and known credits from the issued amount. Compare with the vendor balance without deducting payments twice. Flag missing allocations, discrepancies and overpayments.
5. Compute locally by due date. Separate current invoices from those 1–30, 31–60 and over 60 days past due. Keep unknown due dates separate. Reconcile matter subtotals to the firm total by currency.

## Coverage
For both lists keep page_size=200 and increment page through totalPages even when a page is short. Without totalPages stop on a short page. Report records read and partial coverage on error, truncation, repeated pages or early stop.

## Output
Matter | Currency | Issued | Applied | Open by age | Recent payments | Exceptions | Follow-up
Records read by source / Coverage complete or partial

## Limits
Show partial subtotals only if coverage is incomplete. Withhold the firm balance until both lists reconcile. Unallocated payments do not reduce specific invoices."""


def _requested_transport() -> str:
    return os.environ.get("COSMOLEX_MCP_TRANSPORT", "stdio").strip().lower() or "stdio"


def _host() -> str:
    return os.environ.get("COSMOLEX_MCP_HOST", "127.0.0.1").strip() or "127.0.0.1"


def _port() -> int:
    raw = os.environ.get("PORT", "8080").strip() or "8080"
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"PORT must be an integer, got {raw!r}.") from None


def _csv_env(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [part.strip() for part in raw.split(",") if part.strip()]


def _transport_security() -> TransportSecuritySettings | None:
    """Origin checks are required off loopback; the SDK covers loopback itself."""
    if _host() in _LOOPBACK_HOSTS:
        return None
    allowed_hosts = _csv_env("COSMOLEX_MCP_ALLOWED_HOSTS")
    if not allowed_hosts:
        raise SystemExit(
            "COSMOLEX_MCP_HOST is not loopback; set COSMOLEX_MCP_ALLOWED_HOSTS "
            "to a comma-separated Host allowlist."
        )
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=_csv_env("COSMOLEX_MCP_ALLOWED_ORIGINS"),
    )


def create_serve_app():
    """Stateless Streamable HTTP app. JSON responses stay at the SDK SSE default."""
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        host=_host(),
        stateless_http=True,
        transport_security=_transport_security(),
    )


async def _serve_streamable_http() -> None:
    import uvicorn

    config = uvicorn.Config(
        create_serve_app(),
        host=_host(),
        port=_port(),
        access_log=False,
    )
    await uvicorn.Server(config).serve()


def main():
    transport = _requested_transport()
    if transport == "stdio":
        mcp.run()
        return
    if transport == STREAMABLE_HTTP_TRANSPORT:
        asyncio.run(_serve_streamable_http())
        return
    raise SystemExit(
        "Unsupported COSMOLEX_MCP_TRANSPORT "
        f"{transport!r}; expected 'stdio' or '{STREAMABLE_HTTP_TRANSPORT}'."
    )


if __name__ == "__main__":
    main()
