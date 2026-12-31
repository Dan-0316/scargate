from backend.pricing import format_money
from generated.api_types import Order


def checkout(order: Order) -> int:
    """Return the amount to capture, in cents."""
    return order.subtotal_cents


def receipt(order: Order) -> str:
    return f"{order.order_id} · {format_money(checkout(order), order.currency)}"
