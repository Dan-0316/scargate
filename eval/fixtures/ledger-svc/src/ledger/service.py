import sqlite3

from .fees import calculate_fee
from .models import Entry


class LedgerService:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def get_entry(self, entry_id: int) -> Entry:
        row = self.db.execute("SELECT * FROM ledger_entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise KeyError(entry_id)
        return dict(row, total_cents=row["amount_cents"] + row["fee_cents"])

    def create_entry(self, account_id: str, amount_cents: int, rate_bps: int = 250) -> Entry:
        fee = calculate_fee(amount_cents, rate_bps)
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO ledger_entries(account_id, amount_cents, fee_cents) VALUES (?, ?, ?)",
                (account_id, amount_cents, fee),
            )
        return self.get_entry(cursor.lastrowid)

    def record_refund(self, account_id: str, amount_cents: int) -> Entry:
        if amount_cents <= 0:
            raise ValueError("pass a positive refund magnitude")
        return self.create_entry(account_id, -amount_cents)
