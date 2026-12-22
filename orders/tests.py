import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from backend.testing import make_address, make_order, make_product, make_user
from orders.models import Order, ShippingMethod


class GuestCheckoutTests(APITestCase):
    def setUp(self):
        self.product = make_product(stock=3, price='1000.00')
        self.method = ShippingMethod.objects.create(name='Std', carrier='X', code='std', cost=Decimal('300'))

    def _payload(self, quantity=1):
        return {
            'items': [{'product_id': self.product.id, 'quantity': quantity}],
            'shipping_method_id': self.method.id,
            'guest_email': 'guest@example.com', 'guest_first_name': 'Gu', 'guest_last_name': 'Est',
            'guest_phone': '0712345678',
            'shipping_address': {'street_address': '1 Moi Ave', 'county': 'Nairobi', 'city': 'Nairobi'},
            'payment_method': 'OnDelivery',
        }

    def test_guest_order_decrements_stock_and_returns_tracking_token(self):
        res = self.client.post('/api/orders/orders/', self._payload(2), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(res.data['tracking_token'])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 1)

    def test_cannot_order_more_than_stock(self):
        res = self.client.post('/api/orders/orders/', self._payload(4), format='json')
        self.assertEqual(res.status_code, 400)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 3)
        self.assertEqual(Order.objects.count(), 0)

    def test_non_integer_quantity_is_a_400_not_a_500(self):
        res = self.client.post('/api/orders/orders/', self._payload('2'), format='json')
        self.assertEqual(res.status_code, 400)


@override_settings(SHIPPING_WEBHOOK_SECRET='whsec')
class ShippingWebhookTests(APITestCase):
    def setUp(self):
        self.order = make_order(make_user(), status='shipped', tracking_number='TRK1')

    def _post(self, body, secret='whsec'):
        raw = json.dumps(body).encode()
        sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return self.client.post('/api/orders/webhook/shipping/dhl/', data=raw, content_type='application/json',
                                HTTP_X_WEBHOOK_SIGNATURE=sig)

    def test_valid_signature_updates_order(self):
        self.assertEqual(self._post({'tracking_number': 'TRK1', 'status': 'delivered'}).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'delivered')

    def test_bad_signature_rejected(self):
        self.assertEqual(self._post({'tracking_number': 'TRK1', 'status': 'delivered'}, secret='wrong').status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'shipped')

    def test_unknown_tracking_number_is_404_not_500(self):
        self.assertEqual(self._post({'tracking_number': 'NOPE', 'status': 'delivered'}).status_code, 404)

    @override_settings(SHIPPING_WEBHOOK_SECRET='')
    def test_fails_closed_without_secret(self):
        self.assertEqual(self._post({'tracking_number': 'TRK1', 'status': 'delivered'}).status_code, 503)


class ReturnAuthorizationTests(APITestCase):
    def test_cannot_create_return_for_someone_elses_order(self):
        owner = make_user()
        order = make_order(owner, status='delivered', delivered_date=timezone.now())
        product = make_product()
        item = order.items.create(product=product, quantity=1, price=Decimal('1000'), original_price=Decimal('1000'))
        self.client.force_authenticate(make_user())
        res = self.client.post('/api/orders/returns/', {
            'order_id': order.id, 'reason': 'defective',
            'items': [{'order_item_id': item.id, 'quantity': 1, 'condition': 'unopened'}],
        }, format='json')
        self.assertEqual(res.status_code, 400)


class OrderTotalsAndReportTests(APITestCase):
    def test_discounted_line_is_not_discounted_twice(self):
        order = make_order(make_user(), total='0')
        product = make_product()
        item = order.items.create(product=product, quantity=2, price=Decimal('900'),
                                  original_price=Decimal('1000'), discount=Decimal('100'))
        self.assertEqual(item.total, Decimal('1800'))
        order.refresh_from_db()
        self.assertEqual(order.subtotal, Decimal('1800'))

    def test_daily_report_aggregates_without_field_error(self):
        """Regression: annotation named 'quantity' shadowed the field used in F('quantity')."""
        from unittest import mock
        from orders.tasks import generate_daily_order_report
        order = make_order(make_user(), total='0')
        order.items.create(product=make_product(), quantity=2, price=Decimal('500'), original_price=Decimal('500'))
        with mock.patch('customers.utils.send_mail_to_admins') as send:
            report = generate_daily_order_report()
        self.assertEqual(report['top_products'][0]['units_sold'], 2)
        self.assertEqual(report['top_products'][0]['revenue'], Decimal('1000'))
        send.assert_called_once()



class OrderEmailTests(APITestCase):
    """A customer gets exactly one order-confirmation email per order: not another one when the
    order is confirmed, paid, or auto-confirmed."""

    def run_status_task_inline(self):
        from orders.tasks import update_order_status_task
        return mock.patch('orders.tasks.update_order_status_task.delay',
                          side_effect=lambda *args: update_order_status_task(*args))

    def test_confirmation_sent_once_on_creation_and_not_again_on_confirm(self):
        user = make_user()
        with mock.patch('orders.tasks.send_order_confirmation_email.delay') as confirmation, \
                self.run_status_task_inline():
            with self.captureOnCommitCallbacks(execute=True):
                order = make_order(user)
            self.assertEqual(confirmation.call_count, 1)

            with self.captureOnCommitCallbacks(execute=True):
                order.status = 'confirmed'
                order.save()
            self.assertEqual(confirmation.call_count, 1)

    def test_auto_confirm_paid_orders_sends_no_extra_confirmation(self):
        from orders.tasks import auto_confirm_paid_orders
        user = make_user()
        with mock.patch('orders.tasks.send_order_confirmation_email.delay') as confirmation, \
                self.run_status_task_inline():
            order = make_order(user, payment_status='paid')
            confirmation.reset_mock()

            with self.captureOnCommitCallbacks(execute=True):
                auto_confirm_paid_orders()

            order.refresh_from_db()
            self.assertEqual(order.status, 'confirmed')
            confirmation.assert_not_called()

    def test_confirmation_is_queued_only_after_the_order_is_committed(self):
        user = make_user()
        with mock.patch('orders.tasks.send_order_confirmation_email.delay') as confirmation:
            with self.captureOnCommitCallbacks(execute=True):
                order = make_order(user)
                confirmation.assert_not_called()  # a worker could not see the order yet
            confirmation.assert_called_once_with(order.id)

    def test_rolled_back_order_sends_nothing(self):
        user = make_user()
        with mock.patch('orders.tasks.send_order_confirmation_email.delay') as confirmation, \
                self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(RuntimeError), transaction.atomic():
                make_order(user)
                raise RuntimeError('checkout failed')
        confirmation.assert_not_called()
