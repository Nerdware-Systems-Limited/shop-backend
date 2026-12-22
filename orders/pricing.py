"""Order money rules, shared by the checkout quote and order creation so the two cannot disagree."""
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings

from .branch_utils import calculate_branch_cost

CENT = Decimal('0.01')


def tax_for(subtotal):
    """(rate_percent, amount). Tax is added on top of product prices, not on shipping."""
    rate = Decimal(str(settings.TAX))
    return rate, (subtotal * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)


def shipping_for(lines, subtotal, method=None, branch=None):
    """Shipping charge for ``lines`` of (product, quantity)."""
    if branch:
        weight = sum(float(product.weight) * qty for product, qty in lines if product.weight)
        return calculate_branch_cost(branch, weight).quantize(CENT, rounding=ROUND_HALF_UP)
    if not method:
        return Decimal('0')
    if method.free_shipping_threshold and subtotal >= method.free_shipping_threshold:
        return Decimal('0')
    return method.cost
