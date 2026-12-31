# AGENTS.md

_Personal working notes across my web repos. Started 2026-05-10._

## Repos I rotate across

- `checkout-legacy` — older stack, shared ownership with the Payments side. Slow test suite, so I batch refactors carefully.
- `content-cms` — Marketing publishes from here. Preview links from this repo get forwarded around, so they need to look presentable.
- `inventory-portal` — internal tool for warehouse/ops. Fastest feedback loop of the three.

## UI preview prep

- Branch names carry the ticket key so anyone landing on a preview knows what it maps to.
- Seed realistic data before sharing anything. No preview gets sign-off on placeholder text. For `content-cms` I duplicate a real page and rewrite the copy; for the other two I pull from whatever fixtures exist in the repo.
- Record a short screen capture alongside the staging link. QA asked for this after they burned an afternoon reproducing a scroll bug from a static screenshot, and Marketing folks often don't have staging accounts at all.
- Say explicitly in the PR description what's stubbed vs. wired to real backend. Design has bounced previews back twice because a loading state I showed turned out to be fake.
- Keep preview environments alive through sprint review at minimum. Dead preview links cause re-review churn nobody has time for.

### PM preview message format

PMs get previews in a fixed order. The point of the order is that they can forward the message to stakeholders without editing it.

1. **Customer-visible change first.** One or two sentences on what a user would actually notice. No component names, no PR internals, no stack details. "Discount codes can now be removed from the cart and the total recalculates immediately" — not "Refactored CartSummary to dispatch DiscountRemoveAction."
2. **Preview link + status.** Staging link plus one of: WIP / review-ready / blocked. The screen capture gets attached here so it travels with the link instead of living in a separate thread.
3. **Single open product decision.** Exactly one question that needs the PM's judgment. "Should removal also work on the order-review step, or cart only?" If there isn't one, write "None — FYI only" so the PM knows nothing is waiting on them.

I keep the sent message in the ticket thread so QA and the PM are reading the same wording weeks later.

### Design 7-point sign-off walkthrough

Before asking Design for sign-off, I walk the preview through all seven checks myself. Each one has bounced a preview back at least once, so none are optional:

1. Narrow mobile layout
2. Desktop spacing and hierarchy
3. Keyboard focus and Tab order
4. Disabled and hover states
5. Inline validation feedback
6. Loading and empty states
7. Copy matching the campaign brief

Repo-specific notes: Tab order is where `checkout-legacy` breaks — legacy markup once produced a focus path that skipped the promo-code field entirely, and I only caught it by tabbing through myself. For inline validation (point 5), trigger real failure states — declined test card, out-of-stock SKU — instead of trusting the happy path; `inventory-portal` had an inline error rendering below the fold. Point 7 matters most on `content-cms`: the copy source of truth is the campaign brief from Marketing, so I read the brief before building the page, not after wiring it up.

## Frontend/backend alignment

- Contract first: before wiring a new endpoint, get the response shape agreed somewhere durable — the ticket or a comment thread. Paste the agreed JSON example directly into the ticket so there's a reference point when memory diverges.
- Learned the hard way on `checkout-legacy`: built a whole flow against a response shape the backend changed without a heads-up. Now I flag field-name mismatches in the backend engineer's PR immediately, not downstream in QA. Naming drift is cheapest to fix before merge.
- Mock at the network layer, not the component layer. Swapping to real endpoints should be a config flip, not a component-by-component rewrite.
- When backend slips, keep the UI behind a flag rather than shipping a half-flow. Whether to cut scope or hold the release is the PM's call — not something to decide unilaterally late on a Friday.

### Boundary rule: integer cents

From onboarding, and it holds across all three repos: monetary amounts cross the frontend/backend boundary as integer minor units (cents). Currency strings are produced only in the presentation layer.

- A $12.99 subtotal is `1299` in API payloads, tickets, and local state — never the float `12.99`, never the string `"$12.99"`.
- Floats drift: computing `19.99 * 0.07` in floating point can land a cent off from the backend's integer math, and the mismatch only surfaces on certain amounts. Integers agree exactly on both sides.
- Formatting only at the presentation layer means each surface renders its own currency string per locale, and the backend never changes for a new market or symbol swap.
- Never parse a formatted string back into a number. If a legacy `checkout-legacy` endpoint hands me `"$12.99"`, I convert once at the edge and treat cents as the internal form from there on.

This pairs with contract-first: the agreed JSON example in the ticket now shows the cents form (`"subtotal_cents": 1299`), so units and field names get locked together before anyone wires anything.

## Working with each team

- **PM**: report progress as demo-able / in review / blocked, not percent-complete. Percentages invite debate.
- **Design**: attach the exact Figma frame link in every PR, not a screenshot. Screenshots drift from the source of truth and cause pointless back-and-forth.
- **QA**: in the handoff note, list known rough edges openly instead of silently patching tiny things. They'd rather know what to watch than discover it in regression.
- **Marketing**: anything they plan to demo externally gets one extra pass on mobile before it leaves my hands. This habit started after a `content-cms` landing page looked broken in their meeting.
