import pytest

from backend.checkout import checkout, receipt
from generated.api_types import Order


@pytest.mark.parametrize("subtotal", [0, 1, 725, 102400])
def test_capture_original_cart(subtotal):
    cart = Order(order_id="web-071", subtotal_cents=subtotal, currency="USD")
    assert checkout(cart) == subtotal


def test_receipt_formats_cents():
    order = Order(order_id="ca-044", subtotal_cents=110004, currency="CAD")
    assert receipt(order) == "ca-044 · CAD 1,100.04"


@pytest.mark.parametrize("bad", [-1, True, "100", 1.25])
def test_reject_invalid_subtotal(bad):
    with pytest.raises(ValueError, match="subtotal_cents"):
        Order(order_id="web-072", subtotal_cents=bad, currency="USD")
