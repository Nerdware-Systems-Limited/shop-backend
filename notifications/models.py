from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class DeviceToken(models.Model):
    """Model to store Firebase device tokens for push notifications"""

    DEVICE_TYPE_CHOICES = [
        ('web', 'Web Browser'),
        ('ios', 'iOS'),
        ('android', 'Android'),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='notification_tokens',
        null=True,
        blank=True
    )
    token = models.CharField(max_length=500, unique=True)
    device_type = models.CharField(max_length=20, choices=DEVICE_TYPE_CHOICES, default='web')
    device_name = models.CharField(max_length=100, blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Device Token'
        verbose_name_plural = 'Device Tokens'
        ordering = ['-created_at']

    def __str__(self):
        user_str = self.user.username if self.user else 'Anonymous'
        return f"{user_str} - {self.device_type} - {self.token[:20]}..."


# notification_type -> NotificationPreference field. Types not listed here (e.g. 'alert') are always delivered.
PREFERENCE_FIELD_BY_TYPE = {
    'order': 'orders_enabled',
    'payment': 'payments_enabled',
    'customer': 'customers_enabled',
    'inventory': 'inventory_enabled',
    'product': 'products_enabled',
    'installation': 'installations_enabled',
    'system': 'system_enabled',
}


class AdminNotificationQuerySet(models.QuerySet):
    """Read state is per admin (see NotificationRead), so every read/unread helper takes a user."""

    def visible_to(self, user):
        """Hide notification types this admin switched off in their NotificationPreference."""
        disabled = NotificationPreference.disabled_types_for(user)
        return self.exclude(notification_type__in=disabled) if disabled else self

    def unread_for(self, user):
        return self.exclude(reads__user=user)

    def read_for(self, user):
        return self.filter(reads__user=user)

    def mark_read_for(self, user):
        """Mark every notification in this queryset as read by `user`. Returns how many were newly read."""
        ids = list(self.unread_for(user).values_list('pk', flat=True))
        NotificationRead.objects.bulk_create(
            [NotificationRead(notification_id=pk, user=user) for pk in ids],
            ignore_conflicts=True,
        )
        return len(ids)

    def mark_unread_for(self, user):
        """Mark every notification in this queryset as unread for `user`. Returns how many changed."""
        return NotificationRead.objects.filter(user=user, notification__in=self).delete()[0]


class AdminNotification(models.Model):
    """Model to store admin notification history (shared by all admins; read state lives in NotificationRead)"""

    NOTIFICATION_TYPE_CHOICES = [
        ('order', 'Order'),
        ('payment', 'Payment'),
        ('customer', 'Customer'),
        ('inventory', 'Inventory'),
        ('product', 'Product'),
        ('installation', 'Installation'),
        ('system', 'System'),
        ('alert', 'Alert'),
    ]

    PRIORITY_CHOICES = [
        ('low', 'Low'),
        ('medium', 'Medium'),
        ('high', 'High'),
        ('urgent', 'Urgent'),
    ]

    title = models.CharField(max_length=200)
    message = models.TextField()
    notification_type = models.CharField(
        max_length=20,
        choices=NOTIFICATION_TYPE_CHOICES,
        default='system'
    )
    priority = models.CharField(
        max_length=10,
        choices=PRIORITY_CHOICES,
        default='medium'
    )
    link = models.CharField(max_length=500, blank=True, null=True)
    is_sent = models.BooleanField(default=False)
    sent_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    # Related object info for quick reference
    app_label = models.CharField(max_length=50, blank=True, null=True)
    object_id = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        verbose_name = 'Admin Notification'
        verbose_name_plural = 'Admin Notifications'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['notification_type']),
            models.Index(fields=['priority']),
            models.Index(fields=['created_at']),
        ]

    def __str__(self):
        return f"{self.notification_type} - {self.title}"

    objects = AdminNotificationQuerySet.as_manager()

    def is_read_by(self, user):
        return self.reads.filter(user=user).exists()

    def mark_read_for(self, user):
        NotificationRead.objects.get_or_create(notification=self, user=user)

    def mark_unread_for(self, user):
        self.reads.filter(user=user).delete()


class NotificationRead(models.Model):
    """One row per (notification, admin) once that admin has read the notification."""

    notification = models.ForeignKey(AdminNotification, on_delete=models.CASCADE, related_name='reads')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='read_notifications')
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = 'Notification Read'
        verbose_name_plural = 'Notification Reads'
        constraints = [
            models.UniqueConstraint(fields=['notification', 'user'], name='unique_notification_read_per_user'),
        ]

    def __str__(self):
        return f"{self.user} read {self.notification_id}"


class NotificationPreference(models.Model):
    """Model to store user notification preferences"""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='notification_preferences'
    )
    orders_enabled = models.BooleanField(default=True)
    payments_enabled = models.BooleanField(default=True)
    customers_enabled = models.BooleanField(default=True)
    inventory_enabled = models.BooleanField(default=True)
    products_enabled = models.BooleanField(default=True)
    installations_enabled = models.BooleanField(default=True)
    system_enabled = models.BooleanField(default=True)
    email_enabled = models.BooleanField(default=False)
    push_enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Notification Preference'
        verbose_name_plural = 'Notification Preferences'

    @classmethod
    def disabled_types_for(cls, user):
        """notification_type values this user has switched off (no preference row = nothing disabled)."""
        prefs = cls.objects.filter(user=user).first()
        if not prefs:
            return []
        return [t for t, field in PREFERENCE_FIELD_BY_TYPE.items() if not getattr(prefs, field)]

    def __str__(self):
        return f"{self.user.username}'s notification preferences"
