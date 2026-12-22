"""
URL Configuration for Notifications App
"""

from django.urls import path
from . import views

app_name = 'notifications'

urlpatterns = [
    # Device token management
    path('api/device/register/', views.RegisterDeviceToken.as_view(), name='register_device'),
    path('api/device/unregister/', views.UnregisterDeviceToken.as_view(), name='unregister_device'),

    # Notification management
    path('api/notifications/', views.get_notifications, name='get_notifications'),
    path('api/notifications/<int:notification_id>/read/', views.mark_notification_read, name='mark_read'),
    path('api/notifications/read-all/', views.mark_all_notifications_read, name='mark_all_read'),

    # Test notification
    path('api/notifications/test/', views.test_notification, name='test_notification'),

    # Preferences
    path('api/preferences/', views.notification_preferences, name='preferences'),
    path('api/preferences/update/', views.update_notification_preferences, name='update_preferences'),

    # Webhook
    path('api/webhook/', views.firebase_webhook, name='firebase_webhook'),
]
