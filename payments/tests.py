from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from backend.testing import make_order, make_user
from orders.tokens import generate_order_tracking_token
from payments.models import MpesaConfiguration, MpesaTransaction
from payments.security import signed_callback_url
from payments.services import MpesaCallbackProcessor


def make_config():
    return MpesaConfiguration.objects.create(
        name='Test Config', environment='sandbox', consumer_key='k', consumer_secret='s',
        business_short_code='174379', passkey='p', callback_url='https://test.com/api/payments/callback/',
        is_default=True,
    )


def stk_callback(checkout_id, amount=100, result_code=0, receipt='TEST123'):
    stk = {'MerchantRequestID': 'm1', 'CheckoutRequestID': checkout_id,
           'ResultCode': result_code, 'ResultDesc': 'Success' if result_code == 0 else 'Cancelled'}
    if result_code == 0:
        stk['CallbackMetadata'] = {'Item': [
            {'Name': 'MpesaReceiptNumber', 'Value': receipt},
            {'Name': 'Amount', 'Value': amount},
            {'Name': 'TransactionDate', 'Value': 20240101120000},
            {'Name': 'PhoneNumber', 'Value': 254712345678},
        ]}
    return {'Body': {'stkCallback': stk}}


class CallbackProcessorTests(TestCase):
    def setUp(self):
        self.config = make_config()
        self.user = make_user()
        self.order = make_order(self.user, total='100.00')
        self.txn = MpesaTransaction.objects.create(
            checkout_request_id='co_1', transaction_type='stk_push', phone_number='254712345678',
            amount=Decimal('100.00'), status='processing', configuration=self.config,
            order=self.order, customer=self.user.customer, account_reference=self.order.order_number,
        )

    def test_successful_callback_completes_transaction_and_pays_order(self):
        self.assertTrue(MpesaCallbackProcessor.process_stk_callback(stk_callback('co_1')))
        self.txn.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.txn.status, 'completed')
        self.assertEqual(self.txn.mpesa_receipt_number, 'TEST123')
        self.assertEqual(self.order.payment_status, 'paid')

    def test_amount_mismatch_is_not_accepted(self):
        self.assertFalse(MpesaCallbackProcessor.process_stk_callback(stk_callback('co_1', amount=1)))
        self.txn.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.txn.status, 'processing')
        self.assertNotEqual(self.order.payment_status, 'paid')

    def test_duplicate_callback_is_idempotent_and_sends_no_payment_email(self):
        with mock.patch('payments.tasks.send_payment_confirmation_email.delay') as send, \
                self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(MpesaCallbackProcessor.process_stk_callback(stk_callback('co_1')))
            MpesaCallbackProcessor.process_stk_callback(stk_callback('co_1'))
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'paid')
        # Customers only get the order confirmation, never a separate payment-received email
        self.assertEqual(send.call_count, 0)

    def test_failed_callback_marks_transaction_failed(self):
        with mock.patch('payments.tasks.send_payment_failed_notification.delay'):
            MpesaCallbackProcessor.process_stk_callback(stk_callback('co_1', result_code=1032))
        self.txn.refresh_from_db()
        self.assertEqual(self.txn.status, 'failed')

    def test_unknown_checkout_id_returns_false(self):
        self.assertFalse(MpesaCallbackProcessor.process_stk_callback(stk_callback('nope')))


@override_settings(MPESA_WEBHOOK_SECRET='s3cret', MPESA_ALLOWED_IPS=[], DEBUG=False)
class WebhookAuthTests(APITestCase):
    def test_callback_without_token_is_rejected(self):
        self.assertEqual(self.client.post('/api/payments/callback/', {}, format='json').status_code, 403)

    def test_callback_with_wrong_token_is_rejected(self):
        self.assertEqual(self.client.post('/api/payments/callback/?token=bad', {}, format='json').status_code, 403)

    def test_callback_with_token_is_accepted(self):
        res = self.client.post('/api/payments/callback/?token=s3cret', stk_callback('missing'), format='json')
        self.assertEqual(res.status_code, 200)

    def test_timeout_does_not_downgrade_completed_transaction(self):
        config = make_config()
        txn = MpesaTransaction.objects.create(
            checkout_request_id='co_9', transaction_type='stk_push', phone_number='254712345678',
            amount=Decimal('100'), status='completed', configuration=config, account_reference='x')
        self.client.post('/api/payments/timeout/?token=s3cret', {'CheckoutRequestID': 'co_9'}, format='json')
        txn.refresh_from_db()
        self.assertEqual(txn.status, 'completed')

    @override_settings(MPESA_WEBHOOK_SECRET='')
    def test_fails_closed_when_secret_unset(self):
        self.assertEqual(self.client.post('/api/payments/callback/', {}, format='json').status_code, 403)

    @override_settings(MPESA_ALLOWED_IPS=['196.201.214.200'])
    def test_ip_allowlist_enforced(self):
        res = self.client.post('/api/payments/callback/?token=s3cret', {}, format='json', REMOTE_ADDR='10.0.0.1')
        self.assertEqual(res.status_code, 403)

    @override_settings(MPESA_WEBHOOK_SECRET='s3cret')
    def test_signed_callback_url_appends_token(self):
        self.assertEqual(signed_callback_url('https://x.co/cb/'), 'https://x.co/cb/?token=s3cret')
        self.assertEqual(signed_callback_url('https://x.co/cb/?a=1&token=old'), 'https://x.co/cb/?a=1&token=s3cret')


class GuestPaymentAccessTests(APITestCase):
    """Guest checkout: no JWT, authorised by the order's signed tracking token."""

    def setUp(self):
        make_config()
        self.owner = make_user()
        self.order = make_order(self.owner, total='100.00')
        self.payload = {'order_id': self.order.id, 'phone_number': '0712345678'}

    @mock.patch('payments.views.MpesaPaymentService')
    def test_valid_tracking_token_can_initiate(self, service):
        service.return_value.initiate_order_payment.side_effect = ValueError('internal detail')  # reached == authorised
        token = generate_order_tracking_token(self.order.order_number)
        res = self.client.post('/api/payments/initiate/', {**self.payload, 'tracking_token': token}, format='json')
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('internal detail', res.data['error'])

    def test_no_token_is_forbidden(self):
        self.assertEqual(self.client.post('/api/payments/initiate/', self.payload, format='json').status_code, 403)

    def test_token_for_other_order_is_forbidden(self):
        other = make_order(make_user())
        token = generate_order_tracking_token(other.order_number)
        res = self.client.post('/api/payments/initiate/', {**self.payload, 'tracking_token': token}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_other_logged_in_user_is_forbidden(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.post('/api/payments/initiate/', self.payload, format='json').status_code, 403)


def daraja_response(checkout_id='co_new', code='0'):
    response = mock.Mock(status_code=200)
    response.json.return_value = {'ResponseCode': code, 'MerchantRequestID': 'm', 'CheckoutRequestID': checkout_id,
                                  'errorMessage': 'Safaricom internal text'}
    return response


@mock.patch('payments.services.MpesaAPIClient.get_access_token', return_value='t')
class InitiationTests(APITestCase):
    def setUp(self):
        make_config()
        user = make_user()
        self.order = make_order(user, total='100.40')
        self.client.force_authenticate(user)

    def pay(self):
        return self.client.post('/api/payments/initiate/', {'order_id': self.order.id, 'phone_number': '0712345678'},
                                format='json')

    def test_second_push_while_one_is_pending_is_refused(self, _token):
        with mock.patch('payments.services.requests.post', return_value=daraja_response()) as post:
            self.assertEqual(self.pay().status_code, 201)
            self.assertEqual(self.pay().status_code, 409)
        self.assertEqual(post.call_count, 1)

    def test_can_push_again_once_the_prompt_has_expired(self, _token):
        with mock.patch('payments.services.requests.post', return_value=daraja_response()):
            self.pay()
        MpesaTransaction.objects.update(initiated_at=timezone.now() - timedelta(minutes=3))
        with mock.patch('payments.services.requests.post', return_value=daraja_response('co_2')):
            self.assertEqual(self.pay().status_code, 201)

    def test_refused_push_returns_generic_error_and_does_not_block_a_retry(self, _token):
        with mock.patch('payments.services.requests.post', return_value=daraja_response(code='1')):
            res = self.pay()
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('Safaricom internal', str(res.data))
        with mock.patch('payments.services.requests.post', return_value=daraja_response()):
            self.assertEqual(self.pay().status_code, 201)

    def test_token_failure_does_not_leave_a_pending_record(self, token):
        token.side_effect = RuntimeError('bad credentials for key abc')
        res = self.pay()
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('abc', str(res.data))
        self.assertEqual(MpesaTransaction.objects.get().status, 'failed')

    def test_order_with_cents_is_charged_whole_shillings_and_callback_matches(self, _token):
        with mock.patch('payments.services.requests.post', return_value=daraja_response()) as post:
            self.pay()
        self.assertEqual(post.call_args.kwargs['json']['Amount'], 101)
        self.assertTrue(MpesaCallbackProcessor.process_stk_callback(stk_callback('co_new', amount=101)))
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'paid')


@override_settings(MPESA_WEBHOOK_SECRET='s3cret', MPESA_ALLOWED_IPS=[])
class CallbackQueueTests(APITestCase):
    def post(self):
        return self.client.post('/api/payments/callback/?token=s3cret', stk_callback('co_x'), format='json')

    def test_callback_is_queued_not_processed_inline(self):
        with mock.patch('payments.views.process_mpesa_callback_task.apply_async') as queue, \
                mock.patch('payments.views.MpesaCallbackProcessor.process_stk_callback') as inline:
            self.assertEqual(self.post().status_code, 200)
        queue.assert_called_once()
        inline.assert_not_called()

    def test_falls_back_to_inline_when_the_broker_is_down(self):
        with mock.patch('payments.views.process_mpesa_callback_task.apply_async', side_effect=OSError('no redis')), \
                mock.patch('payments.views.MpesaCallbackProcessor.process_stk_callback', return_value=True) as inline:
            self.assertEqual(self.post().status_code, 200)
        inline.assert_called_once()

    def test_late_success_overrides_an_earlier_failed_mark(self):
        txn = MpesaTransaction.objects.create(
            checkout_request_id='co_x', transaction_type='stk_push', phone_number='254712345678',
            amount=Decimal('100'), status='failed', configuration=make_config(), account_reference='x')
        MpesaCallbackProcessor.process_stk_callback(stk_callback('co_x'))
        txn.refresh_from_db()
        self.assertEqual(txn.status, 'completed')
