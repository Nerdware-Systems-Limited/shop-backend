"""Tool registry: the ONLY way the model reads or changes store state.

Rules every handler follows:
  * scope to ctx.customer -- never trust an id the model supplies without checking ownership
  * return small JSON (the model pays for every token)
  * state changes are `dangerous`: they never run in the model loop; they create a PendingAction
    that the customer must confirm in the UI (POST /confirm/).  A model can't confirm for the user.
  * UI-only payloads (product cards, cart actions) go under the "_ui" key; llm.py strips it
    before the result goes back to the model.
"""
import dataclasses
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Avg, Count, Q
from django.db import transaction
from django.utils import timezone

from chatbot.models import HandoffTicket, PendingAction
from chatbot.services import knowledge

log = logging.getLogger(__name__)
RETURN_WINDOW_DAYS = 30  # mirrors orders.serializers.ReturnCreateSerializer -- the enforced rule


@dataclasses.dataclass
class Ctx:
    conversation: object
    customer: object = None  # customers.Customer or None


@dataclasses.dataclass
class Tool:
    name: str
    description: str
    schema: dict
    handler: callable
    dangerous: bool = False
    auth_required: bool = False

    def spec(self):
        return {'name': self.name, 'description': self.description, 'input_schema': self.schema}


TOOLS: dict[str, Tool] = {}


def tool(name, description, properties=None, required=(), dangerous=False, auth_required=False):
    def deco(fn):
        TOOLS[name] = Tool(
            name, description,
            {'type': 'object', 'properties': properties or {}, 'required': list(required)},
            fn, dangerous, auth_required)
        return fn
    return deco


def _money(v):
    return float(Decimal(v).quantize(Decimal('0.01')))


def _image(p):
    img = next((i for i in p.images.all() if i.is_primary), None) or next(iter(p.images.all()), None)
    try:
        return img.image.url if img else None
    except Exception:
        return None


def _card(p, rating=None):
    return {
        'id': p.id, 'name': p.name, 'slug': p.slug, 'sku': p.sku,
        'brand': p.brand.name, 'category': p.category.name,
        'price': _money(p.current_price), 'original_price': _money(p.price),
        'on_sale': p.current_price < p.price,
        'in_stock': p.stock_quantity > 0, 'stock': p.stock_quantity,
        'rating': rating, 'image': _image(p), 'url': f'/product/{p.slug}',
    }


def _public_products():
    from products.models import Product
    return (Product.objects.filter(is_active=True, visibility='public')
            .select_related('brand', 'category').prefetch_related('images'))


def _ratings(ids):
    from products.models import Review
    rows = (Review.objects.filter(product_id__in=ids, is_approved=True)
            .values('product_id').annotate(avg=Avg('rating'), n=Count('id')))
    return {r['product_id']: (round(float(r['avg']), 1), r['n']) for r in rows}


# ───────────────────────────── catalog ─────────────────────────────
@tool('search_products',
      'Search the live catalog. Use for any product recommendation or availability question. '
      'Prices are in KES. Never recommend a product that did not come from this tool.',
      {'query': {'type': 'string', 'description': 'keywords, e.g. "6.5 inch component speakers"'},
       'category': {'type': 'string', 'description': 'category name or slug'},
       'brand': {'type': 'string'},
       'max_price': {'type': 'number'}, 'min_price': {'type': 'number'},
       'in_stock_only': {'type': 'boolean'},
       'sort': {'type': 'string', 'enum': ['popular', 'price_asc', 'price_desc', 'newest']},
       'limit': {'type': 'integer', 'description': 'max 6'}})
def search_products(ctx, query='', category='', brand='', max_price=None, min_price=None,
                    in_stock_only=False, sort='popular', limit=4):
    qs = _public_products()
    if category:
        qs = qs.filter(Q(category__slug__iexact=category) | Q(category__name__icontains=category))
    if brand:
        qs = qs.filter(Q(brand__slug__iexact=brand) | Q(brand__name__icontains=brand))
    if in_stock_only:
        qs = qs.filter(stock_quantity__gt=0)
    words = [w for w in query.split() if len(w) > 1][:6]

    def text_q(w):
        return (Q(name__icontains=w) | Q(short_description__icontains=w) | Q(brand__name__icontains=w) |
                Q(category__name__icontains=w) | Q(model_number__icontains=w) | Q(sku__icontains=w))

    strict = qs
    for w in words:
        strict = strict.filter(text_q(w))
    if words and not strict.exists():  # fall back to ANY word rather than returning nothing
        any_q = Q()
        for w in words:
            any_q |= text_q(w)
        strict = qs.filter(any_q)
    qs = strict.order_by({'price_asc': 'price', 'price_desc': '-price', 'newest': '-created_at'}
                         .get(sort, '-popularity_score'))
    # price filters apply to the *selling* price (sale-aware), so do them in Python on a bounded set
    items = []
    for p in qs[:60]:
        cp = p.current_price
        if (max_price is not None and cp > Decimal(str(max_price))) or \
           (min_price is not None and cp < Decimal(str(min_price))):
            continue
        items.append(p)
        if len(items) >= min(int(limit or 4), 6):
            break
    ratings = _ratings([p.id for p in items])
    cards = [_card(p, ratings.get(p.id, (None, 0))[0]) for p in items]
    return {'count': len(cards), 'products': cards, '_ui': {'products': cards}}


@tool('get_product_details',
      'Full details of one product: specs, warranty, stock, delivery flags, review summary and recent reviews.',
      {'product_id': {'type': 'integer'}}, ['product_id'])
def get_product_details(ctx, product_id):
    from products.models import Review
    p = _public_products().filter(pk=product_id).first()
    if not p:
        return {'error': 'Product not found'}
    rv = Review.objects.filter(product=p, is_approved=True)
    agg = rv.aggregate(avg=Avg('rating'), n=Count('id'))
    recent = [{'rating': r.rating, 'title': r.title, 'comment': r.comment[:240]}
              for r in rv.order_by('-helpful_count', '-created_at')[:3]]
    card = _card(p, round(float(agg['avg']), 1) if agg['avg'] else None)
    return {**card, 'description': (p.short_description or p.description)[:600],
            'specifications': p.specifications, 'warranty_months': p.warranty_period,
            'condition': p.condition, 'model_number': p.model_number,
            'backorder_allowed': p.backorder_allowed, 'restock_date': str(p.restock_date or ''),
            'review_count': agg['n'], 'recent_reviews': recent, '_ui': {'products': [card]}}


@tool('compare_products', 'Side-by-side comparison of 2-4 products by id.',
      {'product_ids': {'type': 'array', 'items': {'type': 'integer'}, 'minItems': 2, 'maxItems': 4}},
      ['product_ids'])
def compare_products(ctx, product_ids):
    ps = list(_public_products().filter(pk__in=product_ids[:4]))
    ratings = _ratings([p.id for p in ps])
    rows = [{**_card(p, ratings.get(p.id, (None, 0))[0]), 'specifications': p.specifications,
             'warranty_months': p.warranty_period, 'condition': p.condition} for p in ps]
    return {'products': rows, '_ui': {'products': [{k: v for k, v in r.items() if k != 'specifications'}
                                                   for r in rows]}}


@tool('add_to_cart',
      "Offer to add a product to the customer's cart. The cart lives in the customer's browser, so this "
      'shows an Add-to-cart button; it does not change anything until they click it.',
      {'product_id': {'type': 'integer'}, 'quantity': {'type': 'integer'}}, ['product_id'])
def add_to_cart(ctx, product_id, quantity=1):
    p = _public_products().filter(pk=product_id).first()
    if not p:
        return {'error': 'Product not found'}
    if p.stock_quantity <= 0 and not p.backorder_allowed:
        return {'error': 'Out of stock', 'restock_date': str(p.restock_date or '')}
    qty = max(1, min(int(quantity or 1), p.stock_quantity or 1, p.max_quantity_per_order or 10))
    return {'status': 'button_shown', 'product': p.name, 'quantity': qty,
            '_ui': {'cart_action': {'type': 'add_to_cart', 'quantity': qty, 'stock': p.stock_quantity,
                                    'product': _card(p)}}}


@tool('get_shipping_info',
      'Delivery zones, costs, times and the free-shipping threshold, from the live shipping methods table.')
def get_shipping_info(ctx):
    from orders.models import ShippingMethod
    return {'methods': [{'name': m.name, 'carrier': m.carrier, 'cost_kes': _money(m.cost),
                         'free_over_kes': _money(m.free_shipping_threshold) if m.free_shipping_threshold else None,
                         'days': f'{m.estimated_days_min}-{m.estimated_days_max}'}
                        for m in ShippingMethod.objects.filter(is_active=True)[:8]],
            'note': 'Regional zone pricing is in the shipping policy: use search_policy.'}


@tool('search_policy',
      'Look up store policy (returns, shipping, warranty, payment, installation, privacy, terms). '
      'ALWAYS use this before answering a policy question; answer only from what it returns.',
      {'question': {'type': 'string'}}, ['question'])
def search_policy(ctx, question):
    docs = knowledge.search(question)
    return {'documents': docs} if docs else {'documents': [], 'note': 'No policy found. Offer a human agent.'}


# ───────────────────────────── orders ─────────────────────────────
def _order_for(ctx, order_number, email=''):
    """Customer-scoped order lookup. Guests must supply the email used at checkout."""
    from orders.models import Order
    qs = Order.objects.select_related('shipping_address').prefetch_related('items__product')
    if ctx.customer:
        return qs.filter(customer=ctx.customer, order_number__iexact=order_number.strip()).first()
    if email:
        return qs.filter(order_number__iexact=order_number.strip(), is_guest=True,
                         guest_email__iexact=email.strip()).first()
    return None


def _order_summary(o):
    return {'order_number': o.order_number, 'status': o.status, 'payment_status': o.payment_status,
            'payment_method': o.payment_method, 'total_kes': _money(o.total),
            'placed': o.created_at.date().isoformat() if o.created_at else None,
            'carrier': o.carrier, 'tracking_number': o.tracking_number, 'tracking_url': o.tracking_url,
            'estimated_delivery': o.estimated_delivery.date().isoformat() if o.estimated_delivery else None,
            'delivered': o.delivered_date.date().isoformat() if o.delivered_date else None,
            'items': [{'order_item_id': i.id, 'product': i.product.name, 'qty': i.quantity,
                       'price_kes': _money(i.price)} for i in o.items.all()],
            'cancellable': o.is_cancellable}


@tool('list_my_orders', "The signed-in customer's most recent orders.", auth_required=True)
def list_my_orders(ctx):
    from orders.models import Order
    os_ = Order.objects.filter(customer=ctx.customer).order_by('-created_at')[:5]
    return {'orders': [{'order_number': o.order_number, 'status': o.status, 'total_kes': _money(o.total),
                        'placed': o.created_at.date().isoformat() if o.created_at else None} for o in os_]}


@tool('get_order_status',
      'Status, tracking and items of one order. Signed-in customers: order_number only. '
      'Guests must also give the checkout email.',
      {'order_number': {'type': 'string'}, 'email': {'type': 'string', 'description': 'guests only'}},
      ['order_number'])
def get_order_status(ctx, order_number, email=''):
    o = _order_for(ctx, order_number, email)
    if not o:  # identical reply for "doesn't exist" and "not yours": no enumeration
        return {'error': 'No matching order. Check the order number' + ('' if ctx.customer else ' and email') + '.'}
    return _order_summary(o)


@tool('check_return_eligibility', 'Whether an order can be returned now, and which items.',
      {'order_number': {'type': 'string'}}, ['order_number'], auth_required=True)
def check_return_eligibility(ctx, order_number):
    o = _order_for(ctx, order_number)
    if not o:
        return {'error': 'No matching order.'}
    if o.status != 'delivered' or not o.delivered_date:
        return {'eligible': False, 'reason': f'Order is {o.status}; returns open after delivery.'}
    days = (timezone.now() - o.delivered_date).days
    if days > RETURN_WINDOW_DAYS:
        return {'eligible': False, 'reason': f'{days} days since delivery; the window is {RETURN_WINDOW_DAYS} days.'}
    return {'eligible': True, 'days_since_delivery': days, 'days_left': RETURN_WINDOW_DAYS - days,
            'items': _order_summary(o)['items'],
            'note': 'Reason-specific windows and the 15% restocking fee for "changed mind" are in the policy.'}


def _propose(ctx, tool_name, args, summary):
    pa = PendingAction.objects.create(conversation=ctx.conversation, tool=tool_name, arguments=args,
                                      summary=summary, expires_at=timezone.now() + timedelta(minutes=15))
    return {'status': 'awaiting_customer_confirmation',
            'message_for_model': 'A Confirm button is now shown to the customer. Tell them what will '
                                 'happen and ask them to press Confirm. Do NOT say it is done.',
            '_ui': {'pending_action': {'id': str(pa.id), 'summary': summary, 'tool': tool_name}}}


RETURN_REASONS = ['defective', 'wrong_item', 'not_as_described', 'changed_mind', 'too_small', 'too_large',
                  'damaged', 'other']


@tool('request_return',
      'Propose a return for delivered items. Shows the customer a Confirm button; nothing happens until they press it. '
      'Check check_return_eligibility first.',
      {'order_number': {'type': 'string'}, 'reason': {'type': 'string', 'enum': RETURN_REASONS},
       'details': {'type': 'string'},
       'order_item_ids': {'type': 'array', 'items': {'type': 'integer'}, 'description': 'omit = all items'},
       'condition': {'type': 'string', 'description': 'e.g. unopened, used, damaged'}},
      ['order_number', 'reason'], dangerous=True, auth_required=True)
def request_return(ctx, order_number, reason, details='', order_item_ids=None, condition='unspecified'):
    elig = check_return_eligibility(ctx, order_number)
    if not elig.get('eligible'):
        return elig
    return _propose(ctx, 'request_return',
                    {'order_number': order_number, 'reason': reason, 'details': details[:500],
                     'order_item_ids': order_item_ids, 'condition': condition},
                    f'Return items from order {order_number} (reason: {reason.replace("_", " ")})')


def _exec_request_return(ctx, order_number, reason, details, order_item_ids, condition):
    from orders.models import OrderReturn, ReturnItem
    o = _order_for(ctx, order_number)
    if not o or not check_return_eligibility(ctx, order_number).get('eligible'):
        return {'error': 'Order no longer eligible for return.'}
    items = [i for i in o.items.all() if not order_item_ids or i.id in order_item_ids]
    if not items:
        return {'error': 'No matching items on that order.'}
    rr = OrderReturn.objects.create(order=o, reason=reason, reason_details=details)
    for i in items:
        ReturnItem.objects.create(return_request=rr, order_item=i, quantity=i.quantity, condition=condition,
                                  refund_amount=i.price * i.quantity)
    rr.refund_amount = sum(ri.refund_amount for ri in rr.returnitem_set.all())
    rr.save()
    return {'ok': True, 'return_number': rr.return_number, 'refund_estimate_kes': _money(rr.refund_amount),
            'next': 'Our team reviews it and emails return instructions.'}


@tool('cancel_order',
      'Propose cancelling an UNPAID, not-yet-shipped order. Shows a Confirm button. Paid orders need a human: escalate.',
      {'order_number': {'type': 'string'}, 'reason': {'type': 'string'}},
      ['order_number'], dangerous=True, auth_required=True)
def cancel_order(ctx, order_number, reason='Cancelled by customer via chat'):
    o = _order_for(ctx, order_number)
    if not o:
        return {'error': 'No matching order.'}
    if not o.is_cancellable:
        return {'error': f'Order is {o.status} and cannot be cancelled.'}
    if o.is_paid:
        return {'error': 'Order is already paid: cancelling means a refund, which a human must approve.',
                'suggest': 'escalate_to_human'}
    return _propose(ctx, 'cancel_order', {'order_number': order_number, 'reason': reason[:300]},
                    f'Cancel order {order_number} (KES {_money(o.total):,.2f})')


def _exec_cancel_order(ctx, order_number, reason):
    from orders.models import OrderStatusHistory
    o = _order_for(ctx, order_number)
    if not o or not o.is_cancellable or o.is_paid:
        return {'error': 'Order can no longer be cancelled here.'}
    old = o.status
    o.status = 'cancelled'
    o.cancelled_at = timezone.now()
    o._changed_by = ctx.customer.user
    o._skip_history = True  # same flags OrderViewSet.cancel uses
    o.save()
    OrderStatusHistory.objects.create(order=o, old_status=old, new_status='cancelled',
                                      changed_by=ctx.customer.user, notes=reason)
    def queue_email():
        try:
            from orders.tasks import send_cancellation_notification_email
            send_cancellation_notification_email.delay(o.id, reason)
        except Exception:
            log.exception('cancellation email failed to queue')

    transaction.on_commit(queue_email)  # the confirm endpoint runs this inside a transaction
    return {'ok': True, 'order_number': o.order_number, 'status': 'cancelled'}


EXECUTORS = {'request_return': _exec_request_return, 'cancel_order': _exec_cancel_order}


def execute_pending(ctx, pa: PendingAction):
    """Called by the confirm endpoint (a human click), never by the model loop."""
    return EXECUTORS[pa.tool](ctx, **pa.arguments)


# ───────────────────────────── customer / handoff ─────────────────────────────
@tool('get_my_profile', "Signed-in customer's name, loyalty points and default shipping address city.",
      auth_required=True)
def get_my_profile(ctx):
    c = ctx.customer
    addr = c.addresses.filter(address_type='shipping').order_by('-is_default').first()
    return {'name': c.user.get_full_name() or c.user.first_name or 'there', 'loyalty_points': c.loyalty_points,
            'default_shipping_city': addr.city if addr else None}


@tool('escalate_to_human',
      'Hand the chat to a human agent. Use when: customer asks for a person, is upset, a payment/refund '
      'problem needs staff, or you cannot answer from tools/policy after trying.',
      {'reason': {'type': 'string'}, 'priority': {'type': 'string', 'enum': ['normal', 'high']}}, ['reason'])
def escalate_to_human(ctx, reason, priority='normal'):
    conv = ctx.conversation
    ticket, created = HandoffTicket.objects.get_or_create(
        conversation=conv, defaults={'reason': reason[:1000], 'priority': priority})
    if not created and ticket.resolved_at:  # reopen
        ticket.resolved_at, ticket.agent, ticket.reason, ticket.priority = None, None, reason[:1000], priority
        ticket.save()
    conv.status = 'handoff'
    conv.save(update_fields=['status', 'updated_at'])
    try:  # reuse the existing admin push-notification pipeline
        from notifications.services import send_admin_notification
        send_admin_notification(title='Chat needs a human', body=reason[:140], notification_type='system',
                                priority='high' if priority == 'high' else 'medium',
                                link='/admin/chat', data={'conversation_id': str(conv.pk)})
    except Exception:
        log.exception('handoff notification failed')
    return {'status': 'handed_off', 'tell_customer': 'A team member will reply here shortly. '
            'Do not quote any email or phone number unless the customer asks for contact details; '
            'if they do, use search_policy (contact-support).'}


def specs(authenticated: bool):
    """Tool list for the model; sorted for a stable prompt-cache prefix."""
    return [t.spec() for n, t in sorted(TOOLS.items()) if authenticated or not t.auth_required]
