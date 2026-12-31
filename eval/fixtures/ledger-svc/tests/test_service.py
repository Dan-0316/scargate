from contextlib import closing
from pathlib import Path

import pytest

from ledger.db import connect
from ledger.service import LedgerService


@pytest.fixture
def service():
    with closing(connect(":memory:")) as db:
        for script in sorted(Path("migrations").glob("*.sql")):
            db.executescript(script.read_text(encoding="utf-8"))
        yield LedgerService(db)


def test_charge_roundtrip(service):
    entry = service.create_entry("acct-183", 10_000)
    assert entry["total_cents"] == 10_250
    assert service.get_entry(entry["id"]) == entry


def test_refund_direction(service):
    assert service.record_refund("acct-905", 300)["amount_cents"] == -300
    with pytest.raises(ValueError):
        service.record_refund("acct-905", -300)
