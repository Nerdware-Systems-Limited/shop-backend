# orders/signals.py
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from .models import Order, OrderStatusHistory
import threading
import logging

logger = logging.getLogger(__name__)

_order_pre_save_state = threading.local()


# ── Notification config ──────────────────────────────────────────────────────
ORDER_PUSH_NOTIFICATIONS = {
    'new_order': {
        'title': '🛒 New Order Placed',
        'body': 'Order {order_number} has been placed. Total: KES {total}',
        'priority': 'high',
    },
    'confirmed': {
        'title': '✅ Order Confirmed',
        'body': 'Order {order_number} has been confirmed and is being prepared.',
        'priority': 'medium',
    },
    'processing': {
        'title': '⚙️ Order Processing',
        'body': 'Order {order_number} is now being processed.',
        'priority': 'medium',
    },
    'shipped': {
        'title': '📦 Order Shipped',
        'body': 'Order {order_number} is on its way! Tracking: {tracking}',
        'priority': 'high',
    },
    'delivered': {
        'title': '🏠 Order Delivered',
        'body': 'Order {order_number} has been delivered successfully.',
        'priority': 'high',
    },
    'cancelled': {
        'title': '❌ Order Cancelled',
        'body': 'Order {order_number} has been cancelled.',
        'priority': 'high',
    },
    'payment_failed': {
        'title': '⚠️ Payment Failed',
        'body': 'Payment failed for order {order_number}. Please follow up.',
        'priority': 'urgent',
    },
}


def _send_order_admin_push(order, event_key):
    """
    Send a push notification to all admin staff for an order event,
    using notifications.services.send_admin_notification directly.
    Never raises — a push failure must never break the order save.
    """
    config = ORDER_PUSH_NOTIFICATIONS.get(event_key)
    if not config:
        return

    try:
        from notifications.services import send_admin_notification

        customer_email = (
            order.customer.user.email if order.customer
            else (order.guest_email or 'Guest')
        )

        title = config['title']
        body = config['body'].format(
            order_number=order.order_number,
            total=order.total,
            tracking=order.tracking_number or 'N/A',
            customer=customer_email,
        )

        send_admin_notification(
            title=title,
            body=body,
            notification_type='order',
            priority=config['priority'],
            link=f"/admin/orders/order/{order.id}/change/",
            data={
                'event': event_key,
                'order_number': order.order_number,
                'order_id': str(order.id),
                'customer': customer_email,
            }
        )

        logger.info(
            f"Admin push sent [{event_key}] for order {order.order_number}"
        )

    except Exception as e:
        logger.warning(
            f"Admin push failed [{event_key}] for order {order.order_number}: {e}"
        )


# ── Signals ──────────────────────────────────────────────────────────────────

@receiver(pre_save, sender=Order)
def order_pre_save(sender, instance, **kwargs):
    """Capture old status and changed_by BEFORE the save."""
    if instance.pk:
        try:
            old = Order.objects.get(pk=instance.pk)
            _order_pre_save_state.old_status = old.status
        except Order.DoesNotExist:
            _order_pre_save_state.old_status = None
    else:
        _order_pre_save_state.old_status = None

    _order_pre_save_state.changed_by = getattr(instance, '_changed_by', None)


@receiver(post_save, sender=Order)
def order_post_save(sender, instance, created, **kwargs):
    old_status = getattr(_order_pre_save_state, 'old_status', None)
    changed_by = getattr(_order_pre_save_state, 'changed_by', None)
    _order_pre_save_state.old_status = None
    _order_pre_save_state.changed_by = None

    if created:
        from .tasks import send_order_confirmation_email
        # Queue only once the order is committed: a worker is fast enough to look for it while
        # checkout is still saving, and a rolled-back order must not be emailed.
        transaction.on_commit(lambda: send_order_confirmation_email.delay(instance.id))

        OrderStatusHistory.objects.create(
            order=instance,
            old_status='',
            new_status=instance.status,
            changed_by=changed_by,
            notes='Order created',
        )

        # 🔔 Notify admins: new order landed
        transaction.on_commit(lambda: _send_order_admin_push(instance, 'new_order'))

        logger.info(f"New order created: {instance.order_number}")

    else:
        if old_status is not None and old_status != instance.status:
            if not getattr(instance, '_skip_history', False):
                from .tasks import update_order_status_task
                transaction.on_commit(
                    lambda new=instance.status: update_order_status_task.delay(instance.id, old_status, new))

                OrderStatusHistory.objects.create(
                    order=instance,
                    old_status=old_status,
                    new_status=instance.status,
                    changed_by=changed_by,
                    notes=getattr(instance, '_history_notes', None) or 'Status updated',
                )

            # 🔔 Notify admins: status changed (skipped for system-driven changes such as
            # the M-Pesa payment auto-confirm, which would be a second alert for one order)
            if not getattr(instance, '_skip_admin_push', False):
                transaction.on_commit(lambda new=instance.status: _send_order_admin_push(instance, new))

            logger.info(
                f"Order {instance.order_number} status: "
                f"{old_status} → {instance.status}"
            )


@receiver(post_save, sender=OrderStatusHistory)
def status_history_post_save(sender, instance, created, **kwargs):
    if created and instance.changed_by:
        logger.info(
            f"User {instance.changed_by} changed order "
            f"{instance.order.order_number}: "
            f"{instance.old_status} → {instance.new_status}"
        )