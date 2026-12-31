# Checkout Architecture

The storefront checkout consists of two cooperating layers:

- `frontend/`: static HTML/CSS checkout preview and client-side order validation (`order_schema.js`).
- `backend/`: pricing helpers (`pricing.py`) and checkout totals (`checkout.py`) backed by the shared `Order` contract (`generated/api_types.py`).
- `schema/`: JSON schema definitions (`orders.json`) documenting the canonical cart fields (`order_id`, `subtotal_cents`, `currency`).
- `scripts/`: build, codegen, and config utilities (`codegen.py`, `verify_build.py`, `clean_build.py`, `check_config.py`).

## Layout Notes

Keep amounts in integer cents end-to-end; receipt formatting stays in the UI
layer. Check narrow viewport widths and keyboard focus styling when adjusting
`frontend/index.html` or `frontend/styles.css`.
