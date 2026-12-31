from typing import TypedDict


class Entry(TypedDict):
    id: int
    account_id: str
    amount_cents: int
    fee_cents: int
    total_cents: int
    created_at: str
