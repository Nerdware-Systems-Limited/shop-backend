"""
Admin URL Actions for Notifications
Custom admin actions for managing device tokens and notifications
"""

from django.contrib import admin
from django.contrib.admin import site
from django.http import HttpResponseRedirect
from django.urls import reverse
from .models import DeviceToken, AdminNotification


@admin.action(description='Activate selected device tokens')
def activate_tokens(modeladmin, request, queryset):
    updated = queryset.update(is_active=True)
    modeladmin.message_user(request, f'{updated} device token(s) activated.')


@admin.action(description='Deactivate selected device tokens')
def deactivate_tokens(modeladmin, request, queryset):
    updated = queryset.update(is_active=False)
    modeladmin.message_user(request, f'{updated} device token(s) deactivated.')


@admin.action(description='Mark selected notifications as read')
def mark_read(modeladmin, request, queryset):
    updated = queryset.mark_read_for(request.user)
    modeladmin.message_user(request, f'{updated} notification(s) marked as read.')


@admin.action(description='Mark selected notifications as unread')
def mark_unread(modeladmin, request, queryset):
    updated = queryset.mark_unread_for(request.user)
    modeladmin.message_user(request, f'{updated} notification(s) marked as unread.')


@admin.action(description='Delete selected notifications that I have read')
def delete_read_notifications(modeladmin, request, queryset):
    deleted, _ = queryset.read_for(request.user).delete()
    modeladmin.message_user(request, f'{deleted} read notification(s) deleted.')


@admin.action(description='Delete all notifications older than 30 days')
def cleanup_old_notifications(modeladmin, request, queryset):
    from django.utils import timezone
    from datetime import timedelta

    threshold = timezone.now() - timedelta(days=30)
    deleted, _ = queryset.filter(created_at__lt=threshold).delete()
    modeladmin.message_user(request, f'{deleted} old notification(s) deleted.')


# Register actions with models
DeviceTokenAdmin_actions = [activate_tokens, deactivate_tokens]
AdminNotificationAdmin_actions = [mark_read, mark_unread, delete_read_notifications, cleanup_old_notifications]
