"""Abandoned-cart recovery. The real cart is in the browser; CartSnapshot is its server mirror."""
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from chatbot.models import CartSnapshot, Message

log = logging.getLogger(__name__)

# (hours idle, copy). No auto-discounts here: a discount needs a real coupon from the orders app,
# and a bot that invents offers is a liability. Wire a code in `offer` once one exists.
LADDER = [
    (1, "You left {items} in your cart. Want me to answer any questions before you check out?"),
    (24, "Still thinking about {items}? I can compare it with alternatives or check delivery to your area."),
    (72, "Last reminder: {items} are still in your cart, and stock is limited."),
]
MIN_GAP = timedelta(hours=12)


@shared_task(queue='chatbot')
def scan_abandoned_carts():
    now = timezone.now()
    carts = (CartSnapshot.objects.filter(converted=False, nudge_step__lt=len(LADDER))
             .exclude(items=[]).select_related('conversation__customer__user'))
    sent = 0
    for cart in carts:
        hours_idle = (now - cart.updated_at).total_seconds() / 3600
        hours, copy = LADDER[cart.nudge_step]
        if hours_idle < hours or (cart.last_nudge_at and now - cart.last_nudge_at < MIN_GAP):
            continue
        names = ', '.join(i['name'] for i in cart.items[:2]) + (' and more' if len(cart.items) > 2 else '')
        text = copy.format(items=names)
        Message.objects.create(conversation=cart.conversation, role='assistant', content=text,
                               ui={'nudge': True, 'cart_url': '/cart'})
        customer = cart.conversation.customer
        if customer and customer.user.email:  # signed-in only: we hold no consented email for guests
            try:
                send_mail('Your SoundWave cart is waiting', f'{text}\n\n{settings.SITE_URL}/cart',
                          settings.DEFAULT_FROM_EMAIL, [customer.user.email], fail_silently=True)
            except Exception:
                log.exception('cart nudge email failed')
        cart.nudge_step += 1
        cart.last_nudge_at = now
        cart.save(update_fields=['nudge_step', 'last_nudge_at'])
        sent += 1
    return sent
