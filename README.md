<p align="center"><a href="https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-banner&utm_campaign=cosmolex-mcp"><img src="https://image.rosenadvertising.com/datalink/readme-banner-v2.png" alt="DataLink by Rosen Advertising. Ask about hosting." width="100%"></a></p>

# CosmoLex MCP server

## What it does

**“How much time did we record on this matter?”** A Model Context Protocol (MCP) client can ask CosmoLex for the time entries.

```python
list_time_entries(
    matter_id="00000000-0000-4000-8000-000000000001", page=1, page_size=25
)
```

This synthetic result shows 1.5 hours on the only page.

```json
{
  "items": [{"id": "entry-1", "matterId": "00000000-0000-4000-8000-000000000001", "hours": 1.5}],
  "page": 1, "pageSize": 25, "totalCount": 1, "totalPages": 1,
  "meta": {"returned": 1, "requested_limit": 25, "has_more": false}
}
```

Law firms can connect their MCP clients to the ProfitSolv LCS `/v1` Integration API to

- Find a client, check for duplicate matters and open a requested matter.
- Review unbilled hours and expenses alongside invoices and applied payments.
- Identify overdue invoices and reconcile balances by matter and currency.
- Record payments and bank transactions.

## Scope and limits

**43 live tools** (21 read · 15 write · 7 delete) · **43 unavailable operations** · **3 prompts** · **6 resources** and one schema template.

Tools can create, update and delete matters, clients, contacts, time entries, expenses, invoices and transactions. Payments support listing and creation. Documents support listing only. Tasks, timers, calendar, trust accounting, accounts payable, recurring billing and reporting are outside this integration. Text shortcuts require separate access. The connected account's role and OAuth grant determine what it can do. CosmoLex sets rate limits.

Start at `page=1`. Keep filters and `page_size` fixed (default 25, maximum 200) through `totalPages`. Without that field, follow `meta.next_page` or continue to a short page. A full page with unknown coverage has `meta.has_more=null`. Mark totals partial if a page repeats, is truncated or fails, or if you stop early. Filter invoices and expenses locally by `matterId`. Match payment allocations by invoice ID. Withhold balances when coverage is partial. The users and clients resources show up to 100 records each. Their list tools can fetch later pages.

This checkout targets 0.4.0 with MCP 2026-07-28 and the Python SDK `mcp>=2.3,<3`. Install from source for these changes. The older 0.3.0 package predates HTTP support.

## Install

Use Python 3.10 or newer and [uv](https://docs.astral.sh/uv/). From a checkout containing the changes, install the locked dependencies.

```bash
git clone https://github.com/RosenAdvertising/cosmolex-mcp.git
cd cosmolex-mcp
uv sync --locked
```

Register an integration with CosmoLex or ProfitSolv. Set its OAuth redirect to `http://127.0.0.1:8770/callback`. Use the sandbox defaults for testing or set both production hosts for your firm in the setup shell and server environment. Check the [approved hosts](cosmolex_mcp/endpoint_validation.py).

```bash
uv run --locked cosmolex-mcp-setup
```

Enter the integration credentials locally. Setup binds the callback before printing the consent URL. Open that URL in your browser and choose **Allow**. Setup checks the callback path and random state, then exchanges the code and saves tokens. A custom redirect must use HTTP, exactly `127.0.0.1`, an explicit port and a path. Manual code entry is disabled.

Use [the example settings](.env.example) for variable names. Keep secrets out of the checkout and client configuration. The first three values can be stored by setup.

| Variable | Required | Source and purpose |
|---|---|---|
| `COSMOLEX_API_KEY` | Yes | Integration API key from ProfitSolv. |
| `COSMOLEX_CLIENT_ID` | Yes | OAuth client ID from the integration registration. |
| `COSMOLEX_CLIENT_SECRET` | Yes | OAuth secret from the integration registration. |
| `COSMOLEX_BASE_URL` | No | OAuth host. Defaults to `https://sandbox.cosmolex.com`. Production uses `https://law.cosmolex.com`. |
| `COSMOLEX_API_BASE_URL` | No | Approved LCS data host from ProfitSolv. Defaults to the sandbox. |
| `COSMOLEX_REDIRECT_URI` | No | Registered callback. Defaults to the loopback URI above. |
| `COSMOLEX_MCP_USE_KEYRING` | No | Set to `0` in the process environment to disable the OS keyring. Defaults to `1`. |
| `COSMOLEX_MCP_TRANSPORT` | No | Choose `stdio` (default) or `streamable-http`. |
| `COSMOLEX_MCP_HOST` | No | HTTP bind address. Defaults to `127.0.0.1`. |
| `PORT` | No | HTTP port. Defaults to `8080`. |
| `COSMOLEX_MCP_ALLOWED_HOSTS` | Off loopback | Comma-separated Host values from the network operator, including ports. |
| `COSMOLEX_MCP_ALLOWED_ORIGINS` | No | Comma-separated browser origins for a non-loopback deployment. |

## Connect a client

Replace `/absolute/path/to/cosmolex-mcp` with the checkout path. Use the absolute path to `uv` if your desktop client cannot find it. Run the client under the account that completed setup and restart it after saving.

### Claude Desktop

Merge this entry into `claude_desktop_config.json`.

```json
{
  "mcpServers": {
    "cosmolex": {
      "command": "uv",
      "args": ["run", "--locked", "--directory", "/absolute/path/to/cosmolex-mcp", "cosmolex-mcp"]
    }
  }
}
```

### Claude Code

```bash
claude mcp add --transport stdio cosmolex -- uv run --locked --directory "/absolute/path/to/cosmolex-mcp" cosmolex-mcp
```

### Cursor

Merge this entry into `.cursor/mcp.json`.

```json
{
  "mcpServers": {
    "cosmolex": {
      "command": "uv",
      "args": ["run", "--locked", "--directory", "/absolute/path/to/cosmolex-mcp", "cosmolex-mcp"]
    }
  }
}
```

### Codex

Add this section to `~/.codex/config.toml`.

```toml
[mcp_servers.cosmolex]
command = "uv"
args = ["run", "--locked", "--directory", "/absolute/path/to/cosmolex-mcp", "cosmolex-mcp"]
```

## Verify

```bash
uv run --locked cosmolex-mcp-verify
```

This command contacts CosmoLex and requests one user. A successful check prints “Authenticated” and the user count. The output can include personal data. Keep it private. For an offline check, run the [tests](#development).

## Tools

Each tool declares standard MCP hints for read access, destructive effects, idempotence and external access. Create and update tools accept `fields_json`, a JSON object encoded as a string. Updates merge supplied fields with the current record. Keep the record ID outside the JSON object. Use vendor names such as `matterId` for relationships.

<!-- tools:start -->
| Tool | Effect | Purpose |
|---|---|---|
| `list_matters` | Read | Return one page of matters filtered by client_id or matter_name. |
| `get_matter` | Read | Get a matter by ID (GUID). |
| `create_matter` | Write | Create a matter. |
| `update_matter` | Write | Update a matter by ID (GUID). |
| `delete_matter` | Delete | Delete a matter by ID (GUID). |
| `list_clients` | Read | Return one page of clients filtered by name or display_name. |
| `get_client` | Read | Get a client by ID (GUID). |
| `create_client` | Write | Create a client. |
| `update_client` | Write | Update a client by ID (GUID). |
| `delete_client` | Delete | Delete a client by ID (GUID). |
| `list_contacts` | Read | Return one page of firm contacts. |
| `get_contact` | Read | Get a contact by ID (GUID). |
| `create_contact` | Write | Create a contact. |
| `update_contact` | Write | Update a contact by ID (GUID). |
| `delete_contact` | Delete | Delete a contact by ID (GUID). |
| `list_time_entries` | Read | Return one page of time entries, optionally scoped by matter_id. |
| `get_time_entry` | Read | Get a time entry by ID (GUID). |
| `create_time_entry` | Write | Create a time entry. |
| `update_time_entry` | Write | Update a time entry by ID (GUID). |
| `delete_time_entry` | Delete | Delete a time entry by ID (GUID). |
| `list_expenses` | Read | Return one page of firm expenses. |
| `get_expense` | Read | Get an expense card by ID (GUID). |
| `create_expense` | Write | Create an expense card. |
| `update_expense` | Write | Update an expense card by ID (GUID). |
| `delete_expense` | Delete | Delete an expense card by ID (GUID). |
| `list_invoices` | Read | Return one page of firm invoices. |
| `get_invoice` | Read | Get an invoice by ID (GUID). |
| `create_invoice` | Write | Create an invoice and return the vendor response. |
| `update_invoice` | Write | Update an invoice by ID (GUID). |
| `delete_invoice` | Delete | Delete an invoice by ID (GUID). |
| `list_payments` | Read | Return one page of firm payments. |
| `create_payment` | Write | Post an invoice payment and return the vendor response. |
| `list_transactions` | Read | Return one page of bank transactions for a matter_id or bank_id. |
| `get_transaction` | Read | Get a transaction by ID (GUID). |
| `create_transaction` | Write | Post a bank transaction and return the vendor response. |
| `update_transaction` | Write | Update a transaction by ID (GUID). |
| `delete_transaction` | Delete | Delete a transaction by ID (GUID). |
| `list_documents` | Read | Return one page of document metadata. |
| `list_users` | Read | Return one page of users and timekeepers. |
| `get_user` | Read | Get a firm user by numeric ID. |
| `list_text_shortcuts` | Read | Return one page of text shortcuts if authorized. |
| `get_text_shortcut` | Read | Return a text shortcut by numeric ID if authorized. |
| `get_codes` | Read | Return combined UTBMS billing codes for the specified matter. |
<!-- tools:end -->

## Prompts

<!-- prompts:start -->
| Prompt | Arguments | Outcome |
|---|---|---|
| `matter_billing_review` | `matter_id` | Compare unbilled time and expenses with issued invoices and payments. |
| `new_matter_intake` | `client_id` | Omit the ID to look up a name. Check for duplicates, create the requested matter and verify its ID. |
| `accounts_receivable_review` | None | Age unpaid amounts by due date and reconcile allocations by matter. |
<!-- prompts:end -->

## Resources

<!-- resources:start -->
| Resource | Format | Contents |
|---|---|---|
| `cosmolex://users` | JSON | First page of users and timekeepers, up to 100. |
| `cosmolex://clients` | JSON | First page of clients, up to 100. |
| `cosmolex://capabilities` | JSON | Live registry, effects, paging, counts and unavailable names. |
| `cosmolex://guide/workflows` | Markdown | ID sources, filters, paging, billing and intake. |
| `cosmolex://reference/safety` | Markdown | Permissions, error recovery and alternatives for missing operations. |
| `cosmolex://security-notes` | Markdown | Alias of the safety reference. |
<!-- resources:end -->

The separate template `cosmolex://schema/{entity}` provides known write fields as JSON. Use `clients`, `matters`, `contacts`, `time_entries`, `expenses`, `invoices`, `payments` or `transactions`. Check any unknown requirements and enum values in CosmoLex.

## Unavailable operations

These 43 former operations are absent from tool discovery. The LCS API lacks the corresponding features.

| Operation | Reason and alternative |
|---|---|
| `approve_invoice` | No approval endpoint. Review and approve drafts in CosmoLex. |
| `create_ap_bill` | No accounts payable API. Enter the bill in CosmoLex. |
| `create_ap_payment` | No accounts payable API. Pay the vendor in CosmoLex. |
| `create_ap_vendor` | No accounts payable API. Add the vendor in CosmoLex. |
| `delete_ap_bill` | No accounts payable API. Review the bill in CosmoLex before removal. |
| `delete_document` | The API only lists documents. Manage files in CosmoLex. |
| `generate_invoice` | No two-step billing flow. Supply the invoice body to `create_invoice`. |
| `get_activity_codes` | No separate activity list. Read combined codes with `get_codes`. |
| `get_ap_bill` | No accounts payable API. Open the vendor bill in CosmoLex. |
| `get_ap_payment_status` | No accounts payable API. Check payment status in CosmoLex. |
| `get_ap_vendor` | No accounts payable API. View the vendor record in CosmoLex. |
| `get_client_labels` | No label lookup. Check client settings in CosmoLex. |
| `get_client_suggestions` | No autocomplete endpoint. Search by name with `list_clients`. |
| `get_document_default_app` | No app lookup. Check document settings in CosmoLex. |
| `get_document_download_url` | No download links. Open the file in CosmoLex. |
| `get_document_upload_url` | No upload links. Add the file in CosmoLex. |
| `get_ebilling_defaults` | No billing defaults endpoint. Check billing settings in CosmoLex. |
| `get_expense_lookups` | No expense lookup. Review expense options in CosmoLex. |
| `get_firm_summary` | No financial summary endpoint. Review financial reports in CosmoLex. |
| `get_hard_cost_expense_lookups` | No hard cost lookup. Check cost options in CosmoLex. |
| `get_invoice_allocations` | No suggested allocations. Review payment allocations in CosmoLex. |
| `get_invoice_lookups` | No invoice lookup options. Review billing settings in CosmoLex. |
| `get_invoice_payment_lookups` | No payment lookup options. Check the payment form in CosmoLex. |
| `get_matter_labels` | No label lookup. Check matter settings in CosmoLex. |
| `get_matter_type_workflow` | No workflow lookup. Review the matter type in CosmoLex. |
| `get_new_contact_defaults` | No contact defaults endpoint. Check the contact form in CosmoLex. |
| `get_new_expense_lookups` | No expense defaults endpoint. Check the expense form in CosmoLex. |
| `get_new_invoice_lookups` | No invoice defaults endpoint. Review the invoice form in CosmoLex. |
| `get_new_matter_defaults` | No matter defaults endpoint. Review the intake form in CosmoLex. |
| `get_new_matter_definition` | No definition endpoint. Check the matter form in CosmoLex. |
| `get_task_codes` | No separate task list. Read combined codes with `get_codes`. |
| `get_time_entry_lookups` | No entry lookup options. Review time entry settings in CosmoLex. |
| `get_time_grid_lookups` | No grid lookup options. Check the time grid in CosmoLex. |
| `get_transaction_lookups` | No transaction lookup options. Check the bank form in CosmoLex. |
| `list_ap_bills` | No accounts payable API. Review vendor bills in CosmoLex. |
| `list_ap_payments` | No accounts payable API. Review outgoing payments in CosmoLex. |
| `list_ap_vendors` | No accounts payable API. Review vendors in CosmoLex. |
| `list_banks` | No bank directory. Copy the bank ID from CosmoLex. |
| `list_billable_items` | No billing preview. Review unbilled time and costs in CosmoLex. |
| `list_chart_of_accounts` | No accounts directory. View the chart in CosmoLex. |
| `list_timekeepers` | No timekeeper summaries. Page through `list_users` for the roster. |
| `update_ap_bill` | No accounts payable API. Edit the bill in CosmoLex. |
| `update_ap_vendor` | No accounts payable API. Edit the vendor in CosmoLex. |

## Safety

Changes take effect when invoked. Check the target record before overwriting or deleting it. Review invoice amounts, payment allocations and bank IDs before posting. The host uses MCP hints to inform its decisions. CosmoLex permissions control access.

### HTTP mode

Stdio is the default. The optional stateless Streamable HTTP endpoint serves `/mcp` without a session ID. Clients using MCP 2026-07-28 can send independent requests without initialization. Older clients can negotiate on the same endpoint.

> **The HTTP endpoint has no authentication or TLS.** Anyone who can reach it can use the server's credentials for read, write and delete operations. Keep the loopback default or use an authenticating TLS proxy on a private network. Host and Origin checks alone cannot authenticate callers.

```bash
COSMOLEX_MCP_TRANSPORT=streamable-http PORT=8080 uv run --locked cosmolex-mcp
```

Connect to `http://127.0.0.1:8080/mcp`. For a proxy, configure connection and idle timeouts. A legacy event stream can stay open until the client disconnects.

## Security and privacy

The server sends requests to approved ProfitSolv hosts using scoped OAuth. It refreshes access tokens automatically without your CosmoLex password. Credentials come from the process environment, then the operating system keyring, then `~/.cosmolex-mcp/.env`. Tokens are cached in `~/.cosmolex-mcp/tokens.json`. On POSIX, private files use mode `0600`. On Windows, store them in a protected user profile.

Tool results can include privileged legal and financial records. Review the data policies of your MCP client and model provider. Application error logs use status and reason codes and omit credentials, request URLs and vendor response bodies. See [security reporting](SECURITY.md).

## Troubleshooting

| Symptom | Action |
|---|---|
| `AUTH_FAILED` | Run setup again for the correct firm and restart the server. Only a 401 triggers a single automatic refresh and retry. |
| `PERMISSION_DENIED` | Check OAuth scopes and user permissions, especially for text shortcuts. |
| Server missing in the client | Check the absolute path, locked install and whether the app can launch `uv`. Restart the client. |
| `RATE_LIMITED` | Wait for the stated delay or pause briefly. The server makes no automatic rate-limit retries. |
| JSON or unexpected token error | Reserve stdout for MCP traffic. Launch the server command directly, without setup or verification output. |
| HTTP startup or connection failure | Check transport, port, bind address, proxy, allowed hosts and origins. Non-loopback binds require an explicit Host list. |
| `TIMEOUT` or `UPSTREAM_ERROR` | Requests have a 30-second timeout. Check connectivity for reads. Verify any change in CosmoLex before repeating it. |
| `NOT_FOUND` or `VALIDATION_ERROR` | Recheck the ID with the matching list or correct the named input. |
| `UNSUPPORTED` | Check [unavailable operations](#unavailable-operations) and use the suggested alternative. |

## Development

Run the offline suite and contract from the checkout. The lint command requires Ruff.

```bash
uv run --locked pytest -q
uv run --locked pytest -q tests/test_gold_standard_contract.py
ruff check cosmolex_mcp tests
```

The default suite exercises the OAuth callback handler in memory. On a host that permits local HTTP listeners, run `uv run --locked pytest -q tests/loopback_integration.py` to check real port ownership and callback delivery. Neither test path contacts CosmoLex.

When reporting a problem, include the server version, transport and a synthetic example. See the [changelog](CHANGELOG.md) for compatibility changes.

## License

[MIT](LICENSE)

Built and maintained by [Rosen Advertising](https://rosenadvertising.com/).<br>
Ask about hosting with [DataLink](https://rosenadvertising.com/datalink/).
