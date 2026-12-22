from unittest import mock

from django.test import TestCase

from backend.testing import make_user
from notifications import services
from notifications.models import DeviceToken


class MulticastPushTests(TestCase):
    """One push must produce one native notification: data-only payload, title/body inside data."""

    def send(self, tokens, responses):
        class Unregistered(Exception):
            pass

        fake_messaging = mock.MagicMock()
        fake_messaging.UnregisteredError = Unregistered
        fake_messaging.SenderIdMismatchError = type('SenderIdMismatch', (Exception,), {})
        fake_messaging.send_each_for_multicast.return_value = mock.Mock(
            success_count=sum(1 for r in responses if r is None),
            failure_count=sum(1 for r in responses if r is not None),
            responses=[mock.Mock(success=r is None, exception=Unregistered('gone') if r else None) for r in responses],
        )
        with mock.patch.object(services, 'messaging', fake_messaging), \
                mock.patch.object(services.FirebaseService, 'is_available', return_value=True):
            result = services.firebase_service.send_multicast_notification(
                tokens, 'New Order', 'Order 1 placed', {'notification_id': 7, 'link': '/admin/x/'})
        return fake_messaging, result

    def test_payload_is_data_only_so_the_sdk_does_not_add_a_second_notification(self):
        fake, _ = self.send(['t1'], [None])
        kwargs = fake.MulticastMessage.call_args.kwargs
        self.assertNotIn('notification', kwargs)
        self.assertEqual(kwargs['data']['title'], 'New Order')
        self.assertEqual(kwargs['data']['body'], 'Order 1 placed')
        self.assertEqual(kwargs['data']['notification_id'], '7')
        self.assertEqual(kwargs['data']['link'], '/admin/x/')

    def test_unregistered_tokens_are_deactivated(self):
        user = make_user(is_staff=True)
        DeviceToken.objects.create(user=user, token='ok')
        DeviceToken.objects.create(user=user, token='dead')
        self.send(['ok', 'dead'], [None, 'unregistered'])
        self.assertTrue(DeviceToken.objects.get(token='ok').is_active)
        self.assertFalse(DeviceToken.objects.get(token='dead').is_active)
