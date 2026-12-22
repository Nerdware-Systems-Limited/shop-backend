"""
Admin Notification Mixin for Django Apps
Easy integration of push notifications into any admin class
"""

from django.contrib import messages
from django.utils import timezone
from django.urls import reverse
from .models import AdminNotification
from .services import send_admin_notification


class NotificationMixin:
    """
    Mixin to add push notification capabilities to any admin class.

    Usage:
        class OrderAdmin(NotificationMixin, admin.ModelAdmin):
            notification_type = 'order'
            notification_fields = ['status', 'order_number']

            # Override notification methods
            def get_notification_title(self, obj, action):
                return f"Order {obj.order_number}"

            def get_notification_message(self, obj, action):
                return f"Order {action} by admin"
    """

    # Configuration
    notification_type = 'system'  # Type of notification (order, payment, etc.)
    notification_icon = 'fa-bell'  # FontAwesome icon class
    notify_on_save = False  # Send notification on save
    notify_on_delete = False  # Send notification on delete
    notify_on_add = True  # Send notification on add (default: True)
    notify_on_change = True  # Send notification on change (default: True)
    priority = 'medium'  # Default priority

    def send_notification(self, title, message, priority=None, link=None, data=None):
        """
        Send a push notification to all admin users.

        Args:
            title: Notification title
            message: Notification body
            priority: Priority level (low, medium, high, urgent)
            link: Optional link to the related object
            data: Optional additional data payload
        """
        send_admin_notification(
            title=title,
            body=message,
            notification_type=self.notification_type,
            priority=priority or self.priority,
            link=link,
            data=data
        )

    def get_notification_title(self, obj, action):
        """Get notification title for an action. Override for custom titles."""
        return f"{obj._meta.verbose_name.title()} {action.title()}"

    def get_notification_message(self, obj, action):
        """Get notification message for an action. Override for custom messages."""
        return f"{obj._meta.verbose_name.title()} has been {action}."

    def get_object_link(self, obj):
        """Get admin change URL for the object."""
        if obj and obj.pk:
            return reverse(f'admin:{obj._meta.app_label}_{obj._meta.model_name}_change', args=[obj.pk])
        return None

    def _send_save_notification(self, request, obj, action):
        """Internal method to send notification on save actions."""
        if not request.user.is_staff:
            return

        title = self.get_notification_title(obj, action)
        message = self.get_notification_message(obj, action)
        link = self.get_object_link(obj)

        self.send_notification(title, message, link=link)

    def save_model(self, request, obj, form, change):
        """Override to send notification on save."""
        super().save_model(request, obj, form, change)

        action = 'updated' if change else 'created'
        if (change and self.notify_on_change) or (not change and self.notify_on_add):
            self._send_save_notification(request, obj, action)

    def delete_model(self, request, obj):
        """Override to send notification on delete."""
        super().delete_model(request, obj)
        if self.notify_on_delete:
            self._send_save_notification(request, obj, 'deleted')

    def delete_queryset(self, request, queryset):
        """Override to send notification on bulk delete."""
        super().delete_queryset(request, queryset)
        if self.notify_on_delete:
            count = queryset.count()
            self.send_notification(
                title=f"Bulk Delete - {self.notification_type.title()}",
                message=f"{count} {self._meta.verbose_name_plural} were deleted.",
                priority='high'
            )


class OrderNotificationMixin(NotificationMixin):
    """Specialized mixin for Order-related notifications"""

    notification_type = 'order'
    notification_icon = 'fa-shopping-cart'

    def get_notification_title(self, obj, action):
        return f"Order #{obj.order_number}"

    def get_notification_message(self, obj, action):
        status = getattr(obj, 'status', 'Unknown')
        customer = getattr(obj, 'customer', None)
        customer_name = customer.name if customer else 'Unknown'
        return f"Order {action}: {status} - Customer: {customer_name}"


class PaymentNotificationMixin(NotificationMixin):
    """Specialized mixin for Payment-related notifications"""

    notification_type = 'payment'
    notification_icon = 'fa-money-bill-wave'

    def get_notification_title(self, obj, action):
        return f"Payment {getattr(obj, 'transaction_id', 'Unknown')}"

    def get_notification_message(self, obj, action):
        amount = getattr(obj, 'amount', 0)
        status = getattr(obj, 'status', 'Unknown')
        return f"Payment {action}: KES {amount} - Status: {status}"


class CustomerNotificationMixin(NotificationMixin):
    """Specialized mixin for Customer-related notifications"""

    notification_type = 'customer'
    notification_icon = 'fa-user'

    def get_notification_title(self, obj, action):
        return f"Customer: {obj.name}"

    def get_notification_message(self, obj, action):
        email = getattr(obj, 'email', 'No email')
        return f"Customer {action}: {email}"


class InventoryNotificationMixin(NotificationMixin):
    """Specialized mixin for Inventory-related notifications"""

    notification_type = 'inventory'
    notification_icon = 'fa-warehouse'

    def get_notification_title(self, obj, action):
        return f"Inventory: {getattr(obj, 'sku', 'Unknown')}"

    def get_notification_message(self, obj, action):
        quantity = getattr(obj, 'quantity', 0)
        return f"Inventory {action}: Quantity = {quantity}"


class ProductNotificationMixin(NotificationMixin):
    """Specialized mixin for Product-related notifications"""

    notification_type = 'product'
    notification_icon = 'fa-box'

    def get_notification_title(self, obj, action):
        return f"Product: {obj.name}"

    def get_notification_message(self, obj, action):
        price = getattr(obj, 'price', 0)
        return f"Product {action}: KES {price}"


class InstallationNotificationMixin(NotificationMixin):
    """Specialized mixin for Installation-related notifications"""

    notification_type = 'installation'
    notification_icon = 'fa-tools'

    def get_notification_title(self, obj, action):
        return f"Installation #{getattr(obj, 'id', 'Unknown')}"

    def get_notification_message(self, obj, action):
        status = getattr(obj, 'status', 'Unknown')
        return f"Installation {action}: Status = {status}"
