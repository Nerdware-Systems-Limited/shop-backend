from django.test import TestCase
from rest_framework.test import APITestCase

from backend.testing import make_product, make_user
from inventory.models import StockAlert, Warehouse, WarehouseStock


class SignalTests(TestCase):
    def test_low_stock_alert_signal(self):
        user = make_user()
        warehouse = Warehouse.objects.create(name='Test Warehouse', code='TEST', manager=user)
        product = make_product(stock=10)

        WarehouseStock.objects.update_or_create(
            warehouse=warehouse, product=product, defaults={'quantity': 5, 'reorder_point': 10}
        )

        alert = StockAlert.objects.filter(product=product, warehouse=warehouse, alert_type='low_stock').first()
        self.assertIsNotNone(alert)
        self.assertEqual(alert.current_quantity, 5)
        self.assertEqual(alert.threshold_quantity, 10)


class InventoryAccessTests(APITestCase):
    """Inventory is internal: customers must not be able to read it."""

    def test_customer_cannot_read_inventory(self):
        self.client.force_authenticate(make_user())
        for path in ['warehouses', 'stock', 'movements', 'transfers', 'alerts']:
            self.assertEqual(self.client.get(f'/api/inventory/{path}/').status_code, 403, path)
        self.assertEqual(self.client.get('/api/inventory/analytics/').status_code, 403)

    def test_staff_can_read_inventory(self):
        self.client.force_authenticate(make_user(is_staff=True))
        self.assertEqual(self.client.get('/api/inventory/warehouses/').status_code, 200)


class BulkOperationsTests(APITestCase):
    def setUp(self):
        self.staff = make_user(is_staff=True)
        self.warehouse = Warehouse.objects.create(name='W', code='W1', manager=self.staff)
        self.product = make_product(stock=0)
        self.client.force_authenticate(self.staff)

    def _post(self, quantity):
        return self.client.post('/api/inventory/bulk-operations/', {'updates': [
            {'warehouse_id': self.warehouse.id, 'product_id': self.product.id, 'quantity': quantity}]}, format='json')

    def test_bulk_update_sets_quantity(self):
        res = self._post(25)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['successful'], 1)
        self.assertEqual(WarehouseStock.objects.get(warehouse=self.warehouse, product=self.product).quantity, 25)

    def test_negative_or_non_integer_quantity_rejected(self):
        self.assertEqual(self._post(-5).status_code, 400)
        self.assertEqual(self._post('7').status_code, 400)
