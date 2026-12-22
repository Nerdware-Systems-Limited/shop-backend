from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from chatbot.models import Conversation, PendingAction
from chatbot.services import guardrails, tools as T
from customers.models import Address
from orders.models import Order, OrderItem
from products.models import Brand, Category, Product


def fake_response(text=None, tool=None):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5)
    if tool:
        blk = SimpleNamespace(type='tool_use', id='tu_1', name=tool[0], input=tool[1])
        return SimpleNamespace(stop_reason='tool_use', content=[blk], usage=usage)
    return SimpleNamespace(stop_reason='end_turn', content=[SimpleNamespace(type='text', text=text)], usage=usage)


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('a', 'a@x.com', 'pw')
        self.other = User.objects.create_user('b', 'b@x.com', 'pw')
        cat, brand = Category.objects.create(name='Speakers'), Brand.objects.create(name='JBL')
        self.p = Product.objects.create(name='JBL 6.5 Component', sku='J1', description='d', category=cat,
                                        brand=brand, price=5000, stock_quantity=5)
        self.client = APIClient()

    def order(self, user, status='pending', pay='pending'):
        addr = Address.objects.create(customer=user.customer, address_type='shipping', street_address='s',
                                      city='Nairobi', postal_code='1')
        o = Order.objects.create(customer=user.customer, status=status, payment_status=pay, billing_address=addr,
                                 shipping_address=addr, subtotal=5000, total=5000)
        OrderItem.objects.create(order=o, product=self.p, quantity=1, price=5000)
        return o


class ToolTests(Base):
    def ctx(self, user=None):
        conv = Conversation.objects.create(customer=user.customer if user else None)
        return T.Ctx(conversation=conv, customer=user.customer if user else None)

    def test_search_finds_product_and_returns_card(self):
        r = T.search_products(self.ctx(), query='jbl component', max_price=6000)
        self.assertEqual(r['count'], 1)
        self.assertEqual(r['_ui']['products'][0]['url'], f'/product/{self.p.slug}')

    def test_search_price_filter(self):
        self.assertEqual(T.search_products(self.ctx(), query='jbl', max_price=1000)['count'], 0)

    def test_order_lookup_is_customer_scoped(self):
        o = self.order(self.user)
        self.assertEqual(T.get_order_status(self.ctx(self.user), o.order_number)['order_number'], o.order_number)
        self.assertIn('error', T.get_order_status(self.ctx(self.other), o.order_number))
        self.assertIn('error', T.get_order_status(self.ctx(), o.order_number))  # guest w/o email

    def test_cancel_only_proposes_and_refuses_paid(self):
        o = self.order(self.user)
        ctx = self.ctx(self.user)
        r = T.cancel_order(ctx, o.order_number)
        self.assertEqual(r['status'], 'awaiting_customer_confirmation')
        o.refresh_from_db()
        self.assertEqual(o.status, 'pending')  # nothing happened yet
        paid = self.order(self.user, pay='paid')
        self.assertIn('error', T.cancel_order(ctx, paid.order_number))


class EndpointTests(Base):
    def start(self, user=None):
        if user:
            self.client.force_authenticate(user)
        return self.client.post('/api/chatbot/conversations/', {}, format='json').json()

    def test_guest_needs_token(self):
        c = self.start()
        url = f"/api/chatbot/conversations/{c['id']}/messages/"
        self.assertEqual(APIClient().get(url).status_code, 404)
        self.assertEqual(APIClient().get(url, HTTP_X_CHAT_TOKEN=c['token']).status_code, 200)

    @mock.patch('chatbot.services.llm._client')
    def test_loop_runs_tool_then_answers(self, client):
        client.return_value.messages.create.side_effect = [
            fake_response(tool=('search_products', {'query': 'jbl'})), fake_response(text='Try the JBL.')]
        c = self.start()
        r = self.client.post(f"/api/chatbot/conversations/{c['id']}/messages/", {'message': 'speakers?'},
                             format='json', HTTP_X_CHAT_TOKEN=c['token']).json()
        bot = r['messages'][-1]
        self.assertEqual(bot['content'], 'Try the JBL.')
        self.assertEqual(bot['ui']['products'][0]['name'], 'JBL 6.5 Component')

    @mock.patch('chatbot.services.llm._client')
    def test_angry_customer_skips_llm_and_escalates(self, client):
        c = self.start()
        r = self.client.post(f"/api/chatbot/conversations/{c['id']}/messages/",
                             {'message': 'this is a scam, unacceptable'}, format='json',
                             HTTP_X_CHAT_TOKEN=c['token']).json()
        client.return_value.messages.create.assert_not_called()
        self.assertEqual(r['status'], 'handoff')

    def test_confirm_executes_cancel_only_for_owner(self):
        o = self.order(self.user)
        c = self.start(self.user)
        conv = Conversation.objects.get(pk=c['id'])
        T.cancel_order(T.Ctx(conversation=conv, customer=self.user.customer), o.order_number)
        pa = PendingAction.objects.get()
        url = f"/api/chatbot/conversations/{c['id']}/actions/{pa.id}/confirm/"
        guest = APIClient()  # even with the token, a guest can't confirm
        self.assertEqual(guest.post(url, HTTP_X_CHAT_TOKEN=c['token']).status_code, 401)
        r = self.client.post(url)
        self.assertEqual(r.status_code, 200, r.content)
        o.refresh_from_db()
        self.assertEqual(o.status, 'cancelled')
        self.assertEqual(self.client.post(url).status_code, 409)  # not replayable

    def test_pii_masked(self):
        self.assertNotIn('4111', guardrails.mask_pii('my card 4111 1111 1111 1111 ok'))
        self.assertIn('[removed]', guardrails.mask_pii('my pin is 1234'))
