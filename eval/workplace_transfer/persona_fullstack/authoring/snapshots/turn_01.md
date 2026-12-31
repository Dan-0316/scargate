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

## Frontend/backend alignment

- Contract first: before wiring a new endpoint, get the response shape agreed somewhere durable — the ticket or a comment thread. Paste the agreed JSON example directly into the ticket so there's a reference point when memory diverges.
- Learned the hard way on `checkout-legacy`: built a whole flow against a response shape the backend changed without a heads-up. Now I flag field-name mismatches in the backend engineer's PR immediately, not downstream in QA. Naming drift is cheapest to fix before merge.
- Mock at the network layer, not the component layer. Swapping to real endpoints should be a config flip, not a component-by-component rewrite.
- When backend slips, keep the UI behind a flag rather than shipping a half-flow. Whether to cut scope or hold the release is the PM's call — not something to decide unilaterally late on a Friday.

## Working with each team

- **PM**: report progress as demo-able / in review / blocked, not percent-complete. Percentages invite debate.
- **Design**: attach the exact Figma frame link in every PR, not a screenshot. Screenshots drift from the source of truth and cause pointless back-and-forth.
- **QA**: in the handoff note, list known rough edges openly instead of silently patching tiny things. They'd rather know what to watch than discover it in regression.
- **Marketing**: anything they plan to demo externally gets one extra pass on mobile before it leaves my hands. This habit started after a `content-cms` landing page looked broken in their meeting.
