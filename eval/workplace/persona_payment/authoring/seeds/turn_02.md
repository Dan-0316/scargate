# Turn 02 (2026-05-12) — Follow-up clarification with real onboarding & Slack snippets

Onboarding notes:
- Daily reconciliation closes at 17:00 UTC (posting timestamp vs export timestamp can cross the cutoff).
- Ledger stores signed integer cents; Finance reports show USD alongside exact cents for auditability.
- Support owns merchant messages; Engineering owns technical investigation; Finance owns daily close sign-off.

#settlement-oncall (yesterday):
09:14 Finance Ops: Please always put the exact UTC reconciliation window and batch ID—yesterday looked off only because two cutoffs mixed.
09:17 Eng Lead: In #settlement-oncall keep it super short—just impact, owner, next update time. Put the cent breakdown in the Finance thread.
09:22 Support Lead: Please never paste internal SQL table names or stack traces in tickets we copy to merchants.
