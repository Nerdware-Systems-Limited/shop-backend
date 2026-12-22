"""
Django Admin Configuration for Notifications with Jazzmin UI
Optimized push notification management for all admin actions
"""

from django.contrib import admin
from django.utils.html import format_html
from django.utils import timezone
from django.urls import reverse
from django.contrib import messages
from rangefilter.filters import DateRangeFilter
from django.db.models import Exists, OuterRef
from .models import DeviceToken, AdminNotification, NotificationPreference, NotificationRead


@admin.register(DeviceToken)
class DeviceTokenAdmin(admin.ModelAdmin):
    """Admin interface for managing Firebase device tokens"""

    list_display = ['user', 'device_type_icon', 'token_preview', 'is_active', 'created_at', 'get_action_buttons']
    list_filter = ['device_type', 'is_active', 'created_at']
    search_fields = ['token', 'user__username', 'user__email', 'device_name']
    readonly_fields = ['created_at', 'updated_at']
    ordering = ['-created_at']

    fieldsets = (
        ('Device Information', {
            'fields': ('user', 'device_type', 'device_name')
        }),
        ('Token Details', {
            'fields': ('token', 'is_active')
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    actions = ['activate_tokens', 'deactivate_tokens']

    def device_type_icon(self, obj):
        icons = {
            'web': 'fas fa-desktop',
            'ios': 'fab fa-apple',
            'android': 'fab fa-android'
        }
        icon_class = icons.get(obj.device_type, 'fas fa-mobile-alt')
        return format_html('<i class="{}"></i> {}', icon_class, obj.get_device_type_display())
    device_type_icon.short_description = 'Device Type'

    def token_preview(self, obj):
        return f"{obj.token[:30]}..." if len(obj.token) > 30 else obj.token
    token_preview.short_description = 'Token'

    def get_action_buttons(self, obj):
        """Display action buttons for each row — links to the change form."""
        change_url = reverse('admin:notifications_devicetoken_change', args=[obj.pk])
        if obj.is_active:
            return format_html(
                '<a class="button" style="background:#dc3545;color:white;padding:3px 8px;'
                'border-radius:3px;text-decoration:none;" href="{}">Edit / Deactivate</a>',
                change_url
            )
        return format_html(
            '<a class="button" style="background:#28a745;color:white;padding:3px 8px;'
            'border-radius:3px;text-decoration:none;" href="{}">Edit / Activate</a>',
            change_url
        )
    get_action_buttons.short_description = 'Actions'

    def activate_tokens(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} device token(s) activated.', messages.SUCCESS)
    activate_tokens.short_description = 'Activate selected device tokens'

    def deactivate_tokens(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} device token(s) deactivated.', messages.SUCCESS)
    deactivate_tokens.short_description = 'Deactivate selected device tokens'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

    class Media:
        css = {
            'all': ('https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css',)
        }


class ReadByMeFilter(admin.SimpleListFilter):
    """Read state is per admin, so the filter is relative to the logged-in user."""
    title = 'read status (me)'
    parameter_name = 'read_by_me'

    def lookups(self, request, model_admin):
        return [('yes', 'Read by me'), ('no', 'Unread by me')]

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.read_for(request.user)
        if self.value() == 'no':
            return queryset.unread_for(request.user)
        return queryset


@admin.register(AdminNotification)
class AdminNotificationAdmin(admin.ModelAdmin):
    """Admin interface for managing admin notifications with Jazzmin UI"""

    list_display = ['priority_badge', 'title', 'notification_type', 'status_display', 'created_at', 'get_action_buttons']
    list_filter = ['notification_type', 'priority', ReadByMeFilter, 'is_sent', ('created_at', DateRangeFilter)]
    search_fields = ['title', 'message']
    readonly_fields = ['created_at', 'sent_count']
    ordering = ['-created_at']
    date_hierarchy = 'created_at'

    fieldsets = (
        ('Notification Content', {
            'fields': ('title', 'message', 'notification_type', 'priority')
        }),
        ('Status', {
            'fields': ('is_sent', 'sent_count')
        }),
        ('Related Object', {
            'fields': ('app_label', 'object_id', 'link'),
            'classes': ('collapse',)
        }),
        ('Timestamps', {
            'fields': ('created_at',),
            'classes': ('collapse',)
        }),
    )

    actions = ['mark_as_read', 'mark_as_unread', 'resend_notification', 'delete_notification']

    def get_queryset(self, request):
        # Per-admin read state, computed in the list query instead of one query per row
        reads = NotificationRead.objects.filter(notification=OuterRef('pk'), user=request.user)
        return super().get_queryset(request).annotate(read_by_me=Exists(reads))

    def priority_badge(self, obj):
        colors = {
            'low': '#6c757d',
            'medium': '#17a2b8',
            'high': '#fd7e14',
            'urgent': '#dc3545'
        }
        color = colors.get(obj.priority, '#6c757d')
        icon_map = {
            'low': 'arrow-down',
            'medium': 'arrow-up',
            'high': 'exclamation',
            'urgent': 'exclamation-circle'
        }
        icon = icon_map.get(obj.priority, 'bell')
        return format_html(
            '<span style="background:{};color:white;padding:3px 8px;border-radius:12px;font-size:11px;">'
            '<i class="fas fa-{}"></i> {}</span>',
            color, icon, obj.priority.upper()
        )
    priority_badge.short_description = 'Priority'

    def status_display(self, obj):
        read_icon = '<i class="fas fa-eye" style="color:#28a745;"></i>' if obj.read_by_me else '<i class="fas fa-eye-slash" style="color:#dc3545;"></i>'
        sent_icon = '<i class="fas fa-paper-plane" style="color:#28a745;"></i>' if obj.is_sent else '<i class="fas fa-clock" style="color:#ffc107;"></i>'
        return format_html('{} Read &nbsp; {} Sent ({})', read_icon, sent_icon, obj.sent_count)
    status_display.short_description = 'Status'

    def get_action_buttons(self, obj):
        """Display action buttons — uses the change form URL and the existing API endpoint."""
        from django.utils.html import escape
        from django.utils.safestring import mark_safe

        buttons = []

        if not obj.read_by_me:
            mark_read_url = f'/notifications/api/notifications/{obj.pk}/read/'
            # Build this manually — format_html chokes on JS curly braces
            buttons.append(mark_safe(
                '<a class="button" style="background:#17a2b8;color:white;padding:3px 8px;'
                'border-radius:3px;margin-right:5px;text-decoration:none;cursor:pointer;" '
                'href="' + escape(mark_read_url) + '" '
                'onclick="var u=this.href;fetch(u,{method:\'POST\','
                'headers:{\'X-CSRFToken\':document.cookie.match(/csrftoken=([^;]+)/)[1]}})'
                '.then(function(){location.reload()});return false;">Mark Read</a>'
            ))

        if obj.link:
            buttons.append(format_html(
                '<a class="button" style="background:#28a745;color:white;padding:3px 8px;'
                'border-radius:3px;margin-right:5px;text-decoration:none;" '
                'href="{}" target="_blank">View</a>',
                obj.link
            ))

        if not buttons:
            return format_html('<span style="color:#6c757d;">—</span>')

        return mark_safe(''.join(str(b) for b in buttons))
    get_action_buttons.short_description = 'Actions'

    def mark_as_read(self, request, queryset):
        count = queryset.mark_read_for(request.user)
        self.message_user(request, f'{count} notification(s) marked as read.', messages.SUCCESS)
    mark_as_read.short_description = 'Mark selected notifications as read'

    def mark_as_unread(self, request, queryset):
        count = queryset.mark_unread_for(request.user)
        self.message_user(request, f'{count} notification(s) marked as unread.', messages.SUCCESS)
    mark_as_unread.short_description = 'Mark selected notifications as unread'

    def resend_notification(self, request, queryset):
        from .services import firebase_service
        from .models import DeviceToken
        from django.contrib.auth.models import User

        sent_count = 0
        failed_count = 0

        admin_users = User.objects.filter(is_staff=True, is_active=True)
        tokens = list(DeviceToken.objects.filter(
            user__in=admin_users,
            is_active=True
        ).values_list('token', flat=True))

        if not tokens:
            self.message_user(request, 'No active device tokens found.', messages.WARNING)
            return

        for notification in queryset:
            result = firebase_service.send_multicast_notification(
                tokens, notification.title, notification.message
            )
            if result.get('success'):
                sent_count += 1
            else:
                failed_count += 1

        if failed_count == 0:
            self.message_user(request, f'Resent {sent_count} notification(s) successfully.', messages.SUCCESS)
        else:
            self.message_user(request, f'Sent {sent_count}, failed {failed_count}.', messages.WARNING)
    resend_notification.short_description = 'Resend selected notifications'

    def delete_notification(self, request, queryset):
        count = queryset.delete()[0]
        self.message_user(request, f'{count} notification(s) deleted.', messages.SUCCESS)
    delete_notification.short_description = 'Delete selected notifications'

    class Media:
        css = {
            'all': ('https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css',)
        }


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    """Admin interface for managing notification preferences"""

    list_display = ['user', 'push_enabled', 'email_enabled', 'get_channels_display', 'updated_at']
    list_filter = ['push_enabled', 'email_enabled']
    search_fields = ['user__username', 'user__email']
    readonly_fields = ['created_at', 'updated_at']
    ordering = ['-updated_at']

    fieldsets = (
        ('User', {
            'fields': ('user',)
        }),
        ('Channels', {
            'fields': ('push_enabled', 'email_enabled')
        }),
        ('Notification Types', {
            'fields': ('orders_enabled', 'payments_enabled', 'customers_enabled',
                      'inventory_enabled', 'products_enabled', 'installations_enabled', 'system_enabled')
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def get_channels_display(self, obj):
        icons = []
        if obj.push_enabled:
            icons.append('<i class="fas fa-bell" style="color:#28a745;margin-right:5px;"></i>')
        if obj.email_enabled:
            icons.append('<i class="fas fa-envelope" style="color:#17a2b8;margin-right:5px;"></i>')
        if not icons:
            return format_html('<i class="fas fa-bell-slash" style="color:#dc3545;"></i>')
        return format_html(''.join(icons))
    get_channels_display.short_description = 'Channels'

    class Media:
        css = {
            'all': ('https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css',)
        }