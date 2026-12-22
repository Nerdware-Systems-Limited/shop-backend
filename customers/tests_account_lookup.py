from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from .utils import account_users

EMAIL = 'shopper@example.com'


@patch('customers.views.send_welcome_email.delay')
@patch('customers.views.firebase_auth.verify_id_token', return_value={'email': EMAIL, 'email_verified': True, 'name': 'Sam Shopper'})
class GoogleAuthWithGuestAccountTests(APITestCase):
    def setUp(self):
        cache.clear()  # reset the 'auth' throttle

    def guest(self):
        return User.objects.create_user(username=f'guest_{EMAIL}', email=EMAIL, is_active=False)

    def sign_in(self):
        return self.client.post('/api/customers/auth/google/', {'id_token': 'x'}, format='json')

    def test_logs_into_real_account_not_guest(self, *mocks):
        self.guest()
        User.objects.create_user(username='shopper', email=EMAIL)
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['user']['username'], 'shopper')

    def test_guest_only_email_gets_a_new_account(self, *mocks):
        self.guest()
        response = self.sign_in()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['is_new_user'])
        self.assertEqual(account_users(EMAIL).count(), 1)

    def test_unverified_email_is_refused(self, verify_token, *mocks):
        User.objects.create_user(username='shopper', email=EMAIL)
        verify_token.return_value = {'email': EMAIL, 'email_verified': False}
        response = self.sign_in()
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('tokens', response.data)

    def test_deactivated_account_is_refused(self, *mocks):
        User.objects.create_user(username='shopper', email=EMAIL, is_active=False)
        self.assertEqual(self.sign_in().status_code, 403)
        self.assertEqual(User.objects.count(), 1)
