"""Local reference data for CosmoLex discovery and recovery guidance."""

import json

from mcp.server.mcpserver.exceptions import ResourceError

from cosmolex_mcp.client import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

RESOURCE_LIMIT = 100

# The list endpoint is also the source of IDs for each detail and mutation.
LISTS = {
    "list_matters": ("matter", "client_id, matter_name", "status, owner"),
    "list_clients": ("client", "name, display_name", "status"),
    "list_contacts": ("contact", None, "name, email"),
    "list_time_entries": ("time_entry", "matter_id", "date, billing status"),
    "list_expenses": ("expense", None, "matterId, date, billing status"),
    "list_invoices": ("invoice", None, "matterId, date, status"),
    "list_payments": ("payment", None, "invoice allocations, date"),
    "list_transactions": ("transaction", "matter_id or bank_id required", "date"),
    "list_documents": ("document", None, "matterId, name"),
    "list_users": ("user", None, "status, role"),
    "list_text_shortcuts": ("text_shortcut", None, "text"),
}
LOOKUPS = {
    f"{verb}_{entity}": name
    for name, (entity, _, _) in LISTS.items()
    for verb in ("get", "update", "delete", "create")
}
LOOKUPS.update({name: name for name in LISTS})
LOOKUPS["get_codes"] = "list_matters"


def tool_metadata(name: str) -> dict:
    """Pair a discovered operation with its list family and paging policy."""
    group = LOOKUPS[name].removeprefix("list_")
    pagination = None
    if name in LISTS:
        pagination = {
            "class": "PG-A" if LISTS[name][1] else "PG-B",
            "parameters": {
                "page": {"default": 1},
                "page_size": {"default": DEFAULT_PAGE_SIZE, "maximum": MAX_PAGE_SIZE},
            },
        }
    return {"group": group, "pagination": pagination}


UNAVAILABLE = {
    "approve_invoice": "No approval endpoint. Review and approve drafts in CosmoLex.",
    "create_ap_bill": "No accounts payable API. Enter the bill in CosmoLex.",
    "create_ap_payment": "No accounts payable API. Pay the vendor in CosmoLex.",
    "create_ap_vendor": "No accounts payable API. Add the vendor in CosmoLex.",
    "delete_ap_bill": "No accounts payable API. Review the bill in CosmoLex before removal.",
    "delete_document": "The API only lists documents. Manage files in CosmoLex.",
    "generate_invoice": "No two-step billing flow. Supply the invoice body to `create_invoice`.",
    "get_activity_codes": "No separate activity list. Read combined codes with `get_codes`.",
    "get_ap_bill": "No accounts payable API. Open the vendor bill in CosmoLex.",
    "get_ap_payment_status": "No accounts payable API. Check payment status in CosmoLex.",
    "get_ap_vendor": "No accounts payable API. View the vendor record in CosmoLex.",
    "get_client_labels": "No label lookup. Check client settings in CosmoLex.",
    "get_client_suggestions": "No autocomplete endpoint. Search by name with `list_clients`.",
    "get_document_default_app": "No app lookup. Check document settings in CosmoLex.",
    "get_document_download_url": "No download links. Open the file in CosmoLex.",
    "get_document_upload_url": "No upload links. Add the file in CosmoLex.",
    "get_ebilling_defaults": "No billing defaults endpoint. Check billing settings in CosmoLex.",
    "get_expense_lookups": "No expense lookup. Review expense options in CosmoLex.",
    "get_firm_summary": "No financial summary endpoint. Review financial reports in CosmoLex.",
    "get_hard_cost_expense_lookups": "No hard cost lookup. Check cost options in CosmoLex.",
    "get_invoice_allocations": "No suggested allocations. Review payment allocations in CosmoLex.",
    "get_invoice_lookups": "No invoice lookup options. Review billing settings in CosmoLex.",
    "get_invoice_payment_lookups": "No payment lookup options. Check the payment form in CosmoLex.",
    "get_matter_labels": "No label lookup. Check matter settings in CosmoLex.",
    "get_matter_type_workflow": "No workflow lookup. Review the matter type in CosmoLex.",
    "get_new_contact_defaults": "No contact defaults endpoint. Check the contact form in CosmoLex.",
    "get_new_expense_lookups": "No expense defaults endpoint. Check the expense form in CosmoLex.",
    "get_new_invoice_lookups": "No invoice defaults endpoint. Review the invoice form in CosmoLex.",
    "get_new_matter_defaults": "No matter defaults endpoint. Review the intake form in CosmoLex.",
    "get_new_matter_definition": "No definition endpoint. Check the matter form in CosmoLex.",
    "get_task_codes": "No separate task list. Read combined codes with `get_codes`.",
    "get_time_entry_lookups": "No entry lookup options. Review time entry settings in CosmoLex.",
    "get_time_grid_lookups": "No grid lookup options. Check the time grid in CosmoLex.",
    "get_transaction_lookups": "No transaction lookup options. Check the bank form in CosmoLex.",
    "list_ap_bills": "No accounts payable API. Review vendor bills in CosmoLex.",
    "list_ap_payments": "No accounts payable API. Review outgoing payments in CosmoLex.",
    "list_ap_vendors": "No accounts payable API. Review vendors in CosmoLex.",
    "list_banks": "No bank directory. Copy the bank ID from CosmoLex.",
    "list_billable_items": "No billing preview. Review unbilled time and costs in CosmoLex.",
    "list_chart_of_accounts": "No accounts directory. View the chart in CosmoLex.",
    "list_timekeepers": "No timekeeper summaries. Page through `list_users` for the roster.",
    "update_ap_bill": "No accounts payable API. Edit the bill in CosmoLex.",
    "update_ap_vendor": "No accounts payable API. Edit the vendor in CosmoLex.",
}

# Keep unknown vendor requirements distinct from an empty required-field list.
_CREATE_FIELDS = {
    "matters": (
        ["clientId"],
        [
            "billingMethod",
            "dateOpened",
            "matterOwnerId",
            "areaOfLawId",
            "matterName",
            "matterFileNumber",
            "notes",
            "matterTypeId",
        ],
    ),
    "clients": (
        ["name"],
        [
            "displayName",
            "contactSalutation",
            "contactTitle",
            "entityName",
            "address1",
            "clientAsEntity",
            "email",
            "secondaryEmail",
            "cellPhoneNumber",
        ],
    ),
    "contacts": (None, []),
    "time_entries": (["matterId"], []),
    "expenses": (["matterId"], []),
    "invoices": (None, []),
    "payments": (None, []),
    "transactions": (["bankId"], []),
}


def writable_schema(entity: str) -> str:
    """Describe known write fields without requesting firm data."""
    if entity not in _CREATE_FIELDS:
        raise ResourceError("VALIDATION_ERROR: Unknown entity. See the workflow guide.")
    required, optional = _CREATE_FIELDS[entity]
    return json.dumps(
        {
            "entity": entity,
            "input": "fields_json contains an object encoded as a JSON string.",
            "known_create_requirements": required,
            "known_writable_fields": (required or []) + optional,
            "update": None
            if entity == "payments"
            else "Supply a record GUID and non-empty changes.",
            "id_format": "Client and matter GUIDs. Obtain bankId from the web app.",
            "date_format": "YYYY-MM-DD",
            "enum_values": None,
            "limits": "Partial schema. Null means unknown. Check firm-specific requirements and choices in CosmoLex.",
        }
    )
