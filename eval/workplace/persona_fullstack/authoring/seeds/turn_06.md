# Turn 06 (2026-08-14) — August contract drift incident: schema-first codegen

Incident CF-308 (13 Aug): Hand-editing an exported client file caused browser/backend contract drift and was overwritten on the next build.
Decision (effective 14 Aug): `schema/orders.json` is the single source of truth for `Order`. Never hand-edit files under `generated/` (including `generated/api_types.py`) or `frontend/order_schema.js`. Edit `schema/orders.json` (keep existing required fields and give new optional fields explicit defaults) and regenerate both clients.
