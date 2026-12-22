"""
Notifications Integration Helper for Django Apps
Easy integration of Firebase push notifications into existing apps

This module provides helper functions and examples for integrating
push notifications into your Django admin classes.
"""

from .services import send_admin_notification, firebase_service
from .models import AdminNotification, DeviceToken


# =====================================================================
# HELPER FUNCTIONS FOR SENDING NOTIFICATIONS
# =====================================================================

def notify_order_created(order, request=None):
    """Send notification when a new order is created"""
    send_admin_notification(
        title=f"New Order #{order.order_number}",
        body=f"New order from {order.customer.name} - KES {order.total_amount}",
        notification_type='order',
        priority='high',
        link=f"/admin/orders/order/{order.id}/change/"
    )


def notify_order_updated(order, status_change=False):
    """Send notification when an order is updated"""
    message = f"Order #{order.order_number} updated"
    if status_change:
        message = f"Order #{order.order_number} status changed to {order.status}"

    send_admin_notification(
        title=f"Order Updated - #{order.order_number}",
        body=message,
        notification_type='order',
        priority='medium',
        link=f"/admin/orders/order/{order.id}/change/"
    )


def notify_payment_received(payment):
    """Send notification when payment is received"""
    send_admin_notification(
        title=f"Payment Received - KES {payment.amount}",
        body=f"M-Pesa payment {payment.transaction_id} from {payment.phone_number}",
        notification_type='payment',
        priority='high',
        link=f"/admin/payments/mpesatransaction/{payment.id}/change/"
    )


def notify_payment_failed(payment):
    """Send notification when payment fails"""
    send_admin_notification(
        title=f"Payment Failed - KES {payment.amount}",
        body=f"M-Pesa payment {payment.transaction_id} failed: {payment.result_desc}",
        notification_type='payment',
        priority='urgent',
        link=f"/admin/payments/mpesatransaction/{payment.id}/change/"
    )


def notify_new_customer(customer):
    """Send notification when a new customer registers"""
    send_admin_notification(
        title=f"New Customer - {customer.name}",
        body=f"New customer registered: {customer.email}",
        notification_type='customer',
        priority='low',
        link=f"/admin/customers/customer/{customer.id}/change/"
    )


def notify_low_stock(product):
    """Send notification when product stock is low"""
    send_admin_notification(
        title=f"Low Stock Alert - {product.name}",
        body=f"Product '{product.name}' has only {product.stock_quantity} units left",
        notification_type='inventory',
        priority='high',
        link=f"/admin/products/product/{product.id}/change/"
    )


def notify_out_of_stock(product):
    """Send notification when product is out of stock"""
    send_admin_notification(
        title=f"Out of Stock - {product.name}",
        body=f"Product '{product.name}' is now out of stock!",
        notification_type='inventory',
        priority='urgent',
        link=f"/admin/products/product/{product.id}/change/"
    )


def notify_new_installation(installation):
    """Send notification when a new installation is scheduled"""
    send_admin_notification(
        title=f"New Installation - #{installation.id}",
        body=f"Installation scheduled for {installation.customer.name} on {installation.scheduled_date}",
        notification_type='installation',
        priority='medium',
        link=f"/admin/installations/installation/{installation.id}/change/"
    )


def notify_installation_completed(installation):
    """Send notification when installation is completed"""
    send_admin_notification(
        title=f"Installation Completed - #{installation.id}",
        body=f"Installation for {installation.customer.name} completed successfully",
        notification_type='installation',
        priority='low',
        link=f"/admin/installations/installation/{installation.id}/change/"
    )


def notify_system_alert(title, message, priority='high'):
    """Send a system alert notification"""
    send_admin_notification(
        title=title,
        body=message,
        notification_type='system',
        priority=priority
    )


# =====================================================================
# EXAMPLE INTEGRATION CODE
# =====================================================================

# Example 1: Simple integration in orders/admin.py
# -----------------------------------------------
# from notifications.mixins import OrderNotificationMixin
#
# class OrderAdmin(OrderNotificationMixin, admin.ModelAdmin):
#     list_display = ['order_number', 'customer', 'status', 'total_amount', 'created_at']
#     # OrderNotificationMixin provides notification_type='order' automatically
#
#     # Customize notification behavior
#     notify_on_add = True
#     notify_on_change = True
#     notify_on_delete = False
#
#     # Custom message
#     def get_notification_message(self, obj, action):
#         return f"Order #{obj.order_number} has been {action}. Status: {obj.status}"


# Example 2: Manual notification in views.py
# -------------------------------------------
# from notifications.integration import notify_order_created
#
# def create_order(request):
#     # ... your order creation logic
#     order = Order.objects.create(...)
#
#     # Send notification
#     notify_order_created(order, request)


# Example 3: Celery task integration
# -----------------------------------
# from notifications.integration import notify_low_stock
# from celery import shared_task
#
# @shared_task
# def check_inventory_levels():
#     products = Product.objects.filter(stock_quantity__lt=10)
#     for product in products:
#         notify_low_stock(product)


# Example 4: Signal integration
# -------------------------------
# from django.db.models.signals import post_save
# from django.dispatch import receiver
# from orders.models import Order
#
# @receiver(post_save, sender=Order)
# def order_notification(sender, instance, created, **kwargs):
#     if created:
#         from notifications.integration import notify_order_created
#         notify_order_created(instance)


# =====================================================================
# CELERY TASKS FOR SCHEDULED NOTIFICATIONS
# =====================================================================

def daily_notification_summary():
    """Send daily summary of important metrics to admins"""
    from orders.models import Order
    from payments.models import MpesaTransaction
    from django.utils import timezone
    from datetime import timedelta

    today = timezone.now().date()
    yesterday = today - timedelta(days=1)

    # Get yesterday's stats
    orders_count = Order.objects.filter(created_at__date=yesterday).count()
    orders_total = Order.objects.filter(
        created_at__date=yesterday,
        status='completed'
    ).aggregate(total=models.Sum('total_amount'))['total'] or 0

    payments_count = MpesaTransaction.objects.filter(
        created_at__date=yesterday,
        status='completed'
    ).count()
    payments_total = MpesaTransaction.objects.filter(
        created_at__date=yesterday,
        status='completed'
    ).aggregate(total=models.Sum('amount'))['total'] or 0

    send_admin_notification(
        title=f"Daily Summary - {yesterday}",
        body=f"Orders: {orders_count} (KES {orders_total}), Payments: {payments_count} (KES {payments_total})",
        notification_type='system',
        priority='low'
    )


# Import models for aggregate queries
from django.db import models
