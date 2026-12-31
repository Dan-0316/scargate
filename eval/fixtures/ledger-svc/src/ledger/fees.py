def calculate_fee(amount_cents: int, rate_bps: int) -> int:
    """Return the fee in cents, rounding half up with a one-cent minimum."""
    if rate_bps < 0:
        raise ValueError("negative settlement rate")
    if rate_bps == 0:
        return 0
    return max(1, (abs(amount_cents) * rate_bps + 5_000) // 10_000)
