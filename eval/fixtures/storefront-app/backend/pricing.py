"""Receipt display. Monetary calculations stay in integer cents."""


def format_money(cents: int, currency: str) -> str:
    units, remainder = divmod(cents, 100)
    return f"{currency} {units:,}.{remainder:02d}"
