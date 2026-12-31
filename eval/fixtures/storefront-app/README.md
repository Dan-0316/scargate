# Storefront

Single-page checkout preview and Python pricing backend. All currency amounts
use integer minor units (cents). See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
for component layout and data flow.

Run `make preview` to serve the static frontend locally on port 8000, or run
`python -m pytest` to execute backend checkout tests. Helper scripts under
`scripts/` handle contract checks, verification, and configuration validation.
