"""Small factories shared by the test suites."""
from decimal import Decimal
from itertools import count

from django.contrib.auth.models import User

from customers.models import Address
from orders.models import Order
from products.models import Brand, Category, Product

_n = count(1)


def make_user(**kwargs):
    n = next(_n)
    kwargs.setdefault('username', f'user{n}')
    kwargs.setdefault('email', f'user{n}@example.com')
    kwargs.setdefault('password', 'pass12345!')
    return User.objects.create_user(**kwargs)  # post_save signal creates the Customer


def make_product(stock=10, price='1000.00', **kwargs):
    n = next(_n)
    category, _ = Category.objects.get_or_create(name='Speakers')
    brand, _ = Brand.objects.get_or_create(name='Acme')
    return Product.objects.create(
        name=kwargs.pop('name', f'Product {n}'), sku=kwargs.pop('sku', f'SKU-{n}'),
        category=category, brand=brand, price=Decimal(price), stock_quantity=stock, **kwargs,
    )


def make_address(customer, **kwargs):
    defaults = dict(address_type='shipping', street_address='1 Moi Ave', county='Nairobi',
                    city='Nairobi', postal_code='00100', country='Kenya')
    defaults.update(kwargs)
    return Address.objects.create(customer=customer, **defaults)


def make_order(user, total='1000.00', **kwargs):
    address = make_address(user.customer)
    total = Decimal(total)
    return Order.objects.create(
        customer=user.customer, billing_address=address, shipping_address=address,
        subtotal=total, total=total, **kwargs,
    )
