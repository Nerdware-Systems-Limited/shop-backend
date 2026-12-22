from decimal import Decimal

from django.test import override_settings
from rest_framework.test import APITestCase

from backend.testing import make_product, make_user
from inventory.models import Warehouse, WarehouseStock
from inventory.tasks import sync_product_stock_from_warehouses
from orders.models import Order, ShippingBranch, ShippingMethod


class StockConsistencyTests(APITestCase):
    def setUp(self):
        self.method = ShippingMethod.objects.create(name='Std', carrier='X', code='std', cost=Decimal('300'))

    def warehouse(self):
        return Warehouse.objects.create(name='Main', code='MAIN', manager=make_user(), is_primary=True)

    def order(self, product, quantity=3):
        res = self.client.post('/api/orders/orders/', {
            'items': [{'product_id': product.id, 'quantity': quantity}],
            'shipping_method_id': self.method.id,
            'guest_email': 'g@example.com', 'guest_first_name': 'G', 'guest_last_name': 'E',
            'shipping_address': {'street_address': '1 Moi Ave', 'county': 'Nairobi', 'city': 'Nairobi'},
            'payment_method': 'OnDelivery',
        }, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        return Order.objects.get(pk=res.data['id'])

    def assert_stock(self, product, expected, warehouse_rows=True):
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, expected)
        if warehouse_rows:
            row = WarehouseStock.objects.get(product=product)
            self.assertEqual((row.quantity, row.reserved_quantity), (expected, 0))

    def test_sync_keeps_stock_when_there_is_no_warehouse(self):
        product = make_product(stock=10)
        self.order(product)
        sync_product_stock_from_warehouses()
        self.assert_stock(product, 7, warehouse_rows=False)

    def test_sync_keeps_stock_for_product_without_a_warehouse_row(self):
        product = make_product(stock=10)
        self.warehouse()  # created after the product, so it has no row
        sync_product_stock_from_warehouses()
        self.assert_stock(product, 10)

    def test_first_warehouse_row_holds_the_total_not_the_change(self):
        product = make_product(stock=10)
        self.warehouse()
        self.order(product)
        sync_product_stock_from_warehouses()
        self.assert_stock(product, 7)

    def test_a_sale_is_deducted_exactly_once_through_shipping(self):
        self.warehouse()
        product = make_product(stock=10)
        order = self.order(product)
        for status in ['confirmed', 'processing', 'shipped', 'delivered']:
            order.status = status
            order.save()
            self.assert_stock(product, 7)
        sync_product_stock_from_warehouses()
        self.assert_stock(product, 7)

    def test_cancelling_a_confirmed_order_returns_the_stock_once(self):
        self.warehouse()
        product = make_product(stock=10)
        order = self.order(product)
        order.status = 'confirmed'
        order.save()
        self.client.force_authenticate(make_user(is_staff=True))
        res = self.client.post(f'/api/orders/orders/{order.order_number}/cancel/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        sync_product_stock_from_warehouses()
        self.assert_stock(product, 10)


@override_settings(TAX=16)
class QuoteMatchesOrderTests(APITestCase):
    def test_quote_and_order_agree_on_tax_and_heavy_branch_shipping(self):
        product = make_product(stock=10, price='1000.50', weight=Decimal('4'))
        method = ShippingMethod.objects.create(name='G', carrier='X', code='g', cost=Decimal('300'))
        branch = ShippingBranch.objects.create(
            shipping_method=method, branch='Nairobi', total=Decimal('500'), excess_per_kg=Decimal('65'))
        items = [{'product_id': product.id, 'quantity': 2}]
        address = {'street_address': '1 Moi Ave', 'county': 'Nairobi', 'city': 'Nairobi'}

        quote = self.client.post('/api/orders/shipping-methods/calculate/', {
            'shipping_method_id': method.id, 'items': items, 'country': 'Kenya', 'postal_code': '00100',
            'address': address,
        }, format='json').data
        order = self.client.post('/api/orders/orders/', {
            'items': items, 'shipping_method_id': method.id, 'shipping_branch_id': branch.id,
            'guest_email': 'g@example.com', 'guest_first_name': 'G', 'guest_last_name': 'E',
            'shipping_address': address, 'payment_method': 'OnDelivery',
        }, format='json').data

        self.assertEqual(Decimal(order['tax_amount']), Decimal('320.16'))
        self.assertEqual(Decimal(str(quote['tax_amount'])), Decimal(order['tax_amount']))
        self.assertEqual(Decimal(str(quote['recommended_branch']['cost'])), Decimal(order['shipping_cost']))
        self.assertEqual(Decimal(order['total']), Decimal('2001.00') + Decimal('320.16') + Decimal('695'))
