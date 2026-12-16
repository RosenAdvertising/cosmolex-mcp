# Changelog

## 0.4.0 (unreleased)

- Discover 43 live tools with explicit MCP annotations. The 43 operations unsupported by LCS are now listed separately in capabilities, safety and the README. Remove calls to these names from client configurations.
- Read the workflow guide, safety reference and capabilities without contacting CosmoLex. The existing security notes URI serves the same safety guidance.
- Use the three revised prompts for matter billing, client intake and receivables. Billing instructions now account for multiple pages and payment allocations.
- Read pagination details in `meta`. Document lists that previously returned a bare array now put that array in `items`.
- Handle expected tool errors by their leading code. Unexpected failures remain masked.
- Optionally serve stateless Streamable HTTP. Stdio remains the default.
