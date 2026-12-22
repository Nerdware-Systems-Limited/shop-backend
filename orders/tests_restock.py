from decimal import Decimal
from unittest import mock

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.test import APITestCase

from backend.testing import make_order, make_product, make_user
from inventory.models import Warehouse, WarehouseStock
from orders.models import Order


class RestockTests(APITestCase):
    """Closing an unshipped order returns its stock exactly once, whichever route closes it."""

    def setUp(self):
        self.staff = make_user(is_staff=True, is_superuser=True)
        Warehouse.objects.create(name='Main', code='MAIN', manager=self.staff, is_primary=True)
        self.product = make_product(stock=7)  # 3 of 10 already taken by the order below
        self.customer = make_user()
        self.order = make_order(self.customer, total='0')
        self.order.items.create(product=self.product, quantity=3, price=Decimal('100'), original_price=Decimal('100'))
        self.order.refresh_from_db()
        self.url = f'/api/orders/orders/{self.order.order_number}/'

    def assert_stock(self, expected):
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, expected)
        self.assertEqual(WarehouseStock.objects.get(product=self.product).quantity, expected)

    def test_update_status(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.post(self.url + 'update_status/', {'status': 'cancelled'}).status_code, 200)
        self.assert_stock(10)

    def test_patch(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.patch(self.url, {'status': 'cancelled'}).status_code, 200)
        self.assert_stock(10)

    def test_django_admin_bulk_action_and_repeat(self):
        model_admin = admin.site._registry[Order]
        request = mock.Mock(user=self.staff)
        with mock.patch.object(model_admin, 'message_user'):
            model_admin.mark_as_cancelled(request, Order.objects.all())
            model_admin.mark_as_cancelled(request, Order.objects.all())
            model_admin.mark_as_shipped(request, Order.objects.all())  # closed orders are left alone
        self.assert_stock(10)
        self.assertEqual(Order.objects.get(pk=self.order.pk).status, 'cancelled')

    def test_auto_cancel_task(self):
        from orders.tasks import auto_cancel_unpaid_orders
        Order.objects.update(created_at=timezone.now() - timezone.timedelta(days=2))
        with mock.patch('orders.tasks.send_cancellation_notification_email.delay'):
            auto_cancel_unpaid_orders()
        self.assert_stock(10)

    def test_auto_cancel_leaves_cash_on_delivery_orders_alone(self):
        from orders.tasks import auto_cancel_unpaid_orders
        Order.objects.update(payment_method='OnDelivery', created_at=timezone.now() - timezone.timedelta(days=2))
        auto_cancel_unpaid_orders()
        self.assertEqual(Order.objects.get(pk=self.order.pk).status, 'pending')
        self.assert_stock(7)

    def test_cancel_then_refund_does_not_restock_twice(self):
        for status in ['cancelled', 'refunded']:
            self.order.status = status
            self.order.save()
        self.assert_stock(10)

    def test_closed_order_cannot_be_revived(self):
        self.order.status = 'cancelled'
        self.order.save()
        self.client.force_authenticate(self.staff)
        for path, body in [('update_status/', {'status': 'processing'}), ('mark_as_processing/', {}),
                           ('mark_as_delivered/', {}), ('add_tracking/', {'carrier': 'X', 'tracking_number': '1'})]:
            self.assertEqual(self.client.post(self.url + path, body).status_code, 400, path)
        self.assertEqual(self.client.patch(self.url, {'status': 'pending'}).status_code, 400)
        self.order.status = 'pending'
        with self.assertRaises(ValidationError):
            self.order.save()
        self.assert_stock(10)

    def test_shipped_goods_are_not_restocked_even_if_put_on_hold(self):
        for status in ['shipped', 'on_hold', 'cancelled']:
            self.order.status = status
            self.order.save()
        self.assert_stock(7)

    def test_only_staff_can_decline_restocking(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(self.url + 'cancel/', {'restock_items': False}).status_code, 200)
        self.assert_stock(10)

    def test_staff_can_decline_restocking(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.post(self.url + 'cancel/', {'restock_items': False}).status_code, 200)
        self.assert_stock(7)

    def test_delivery_awards_loyalty_points_once(self):
        self.client.force_authenticate(self.staff)
        with mock.patch('orders.views.update_order_status_task.delay') as notify, \
                mock.patch('orders.tasks.award_order_loyalty_points.delay') as award:
            self.client.post(self.url + 'update_status/', {'status': 'delivered'})
        notify.assert_called_once()
        award.assert_not_called()  # the status task does it


class AdminScreenApiTests(APITestCase):
    def setUp(self):
        self.staff = make_user(is_staff=True)
        self.order = make_order(make_user(), total='100.00', guest_phone='0700111222')

    def test_staff_search_and_payment_search(self):
        from payments.models import MpesaTransaction
        from payments.tests import make_config
        MpesaTransaction.objects.create(
            transaction_type='stk_push', phone_number='254712000111', amount=Decimal('100'), status='failed',
            configuration=make_config(), account_reference=self.order.order_number, order=self.order)
        self.client.force_authenticate(self.staff)
        res = self.client.get('/api/orders/orders/', {'search': '0700111222'})
        self.assertEqual([o['order_number'] for o in res.data['results']], [self.order.order_number])
        self.assertIn('payment_method', res.data['results'][0])
        for term in ['712000', self.order.order_number]:
            self.assertEqual(self.client.get('/api/payments/transactions/', {'search': term}).data['count'], 1)
        self.assertEqual(self.client.get('/api/payments/transactions/', {'search': 'zzz'}).data['count'], 0)
        self.assertEqual(self.client.get('/api/payments/transactions/stats/').status_code, 200)
        self.assertEqual(self.client.get('/api/payments/refunds/').status_code, 200)

    def test_retry_refused_for_paid_order(self):
        from payments.models import MpesaTransaction
        from payments.tests import make_config
        txn = MpesaTransaction.objects.create(
            transaction_type='stk_push', phone_number='254712000111', amount=Decimal('100'), status='failed',
            configuration=make_config(), account_reference='x', order=self.order)
        Order.objects.filter(pk=self.order.pk).update(payment_status='paid')
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.post(f'/api/payments/transactions/{txn.pk}/retry/').status_code, 400)
