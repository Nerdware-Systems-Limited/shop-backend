"""
Views for managing Firebase push notifications in Django Admin
"""
from django.utils import timezone
from django.http import JsonResponse
from django.views import View
from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import csrf_exempt
from django.contrib.admin.views.decorators import staff_member_required
from django.utils.decorators import method_decorator
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404
import json
import logging

from .models import DeviceToken, AdminNotification, NotificationPreference, NotificationRead
from .services import firebase_service, send_admin_notification

logger = logging.getLogger(__name__)


@method_decorator(staff_member_required, name='dispatch')
class RegisterDeviceToken(View):
    """API endpoint to register a Firebase device token"""

    def post(self, request):
        try:
            data = json.loads(request.body)
            token = data.get('token')
            device_type = data.get('device_type', 'web')
            device_name = data.get('device_name', '')

            if not token:
                return JsonResponse({'success': False, 'error': 'Token is required'}, status=400)

            # Create or update device token
            device_token, created = DeviceToken.objects.update_or_create(
                token=token,
                defaults={
                    'user': request.user,
                    'device_type': device_type,
                    'device_name': device_name
                }
            )

            # Create notification preferences if not exists
            NotificationPreference.objects.get_or_create(user=request.user)

            # Subscribe to admin topic
            if firebase_service.is_available():
                firebase_service.subscribe_to_topic([token], 'admin_notifications')

            return JsonResponse({
                'success': True,
                'created': created,
                'message': 'Device token registered successfully'
            })

        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON'}, status=400)
        except Exception as e:
            logger.error(f"Error registering device token: {str(e)}")
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(staff_member_required, name='dispatch')
class UnregisterDeviceToken(View):
    """API endpoint to unregister a Firebase device token"""

    def post(self, request):
        try:
            data = json.loads(request.body)
            token = data.get('token')

            if not token:
                return JsonResponse({'success': False, 'error': 'Token is required'}, status=400)

            # Find and deactivate token
            device_token = get_object_or_404(DeviceToken, token=token, user=request.user)
            device_token.is_active = False
            device_token.save()

            # Unsubscribe from admin topic
            if firebase_service.is_available():
                firebase_service.unsubscribe_from_topic([token], 'admin_notifications')

            return JsonResponse({
                'success': True,
                'message': 'Device token unregistered successfully'
            })

        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON'}, status=400)
        except Exception as e:
            logger.error(f"Error unregistering device token: {str(e)}")
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_GET
def get_notifications(request):
    """API endpoint to get recent admin notifications"""
    try:
        limit = int(request.GET.get('limit', 20))
        offset = int(request.GET.get('offset', 0))

        visible = AdminNotification.objects.visible_to(request.user)
        notifications = list(visible[offset:offset + limit])
        total_count = visible.count()

        # Read state is per admin: look up this user's reads for the page in one query
        read_at_by_id = dict(
            NotificationRead.objects
            .filter(user=request.user, notification__in=notifications)
            .values_list('notification_id', 'read_at')
        )

        notifications_data = []
        for notif in notifications:
            notifications_data.append({
                'id': notif.id,
                'title': notif.title,
                'message': notif.message,
                'type': notif.notification_type,
                'priority': notif.priority,
                'is_read': notif.id in read_at_by_id,
                'link': notif.link,
                'created_at': notif.created_at.isoformat(),
                'read_at': read_at_by_id[notif.id].isoformat() if notif.id in read_at_by_id else None
            })

        unread_count = visible.unread_for(request.user).count()

        return JsonResponse({
            'success': True,
            'notifications': notifications_data,
            'total_count': total_count,
            'unread_count': unread_count
        })

    except Exception as e:
        logger.error(f"Error fetching notifications: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_POST
def mark_notification_read(request, notification_id):
    """Mark a specific notification as read"""
    try:
        notification = get_object_or_404(AdminNotification, id=notification_id)
        notification.mark_read_for(request.user)
        return JsonResponse({'success': True})
    except Exception as e:
        logger.error(f"Error marking notification as read: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_POST
def mark_all_notifications_read(request):
    """Mark all notifications as read"""
    try:
        count = AdminNotification.objects.visible_to(request.user).mark_read_for(request.user)
        return JsonResponse({
            'success': True,
            'marked_count': count
        })
    except Exception as e:
        logger.error(f"Error marking all notifications as read: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_POST
def test_notification(request):
    """Send a test notification to the current user's devices"""
    try:
        tokens = list(DeviceToken.objects.filter(
            user=request.user,
            is_active=True
        ).values_list('token', flat=True))

        if not tokens:
            return JsonResponse({
                'success': False,
                'error': 'No device tokens found for this user. Please enable push notifications.'
            }, status=400)

        result = firebase_service.send_multicast_notification(
            tokens,
            title='Test Notification',
            body='This is a test notification from SoundWave Admin!',
            data={'type': 'test'}
        )

        if result.get('success'):
            # Create notification record
            AdminNotification.objects.create(
                title='Test Notification',
                message='This is a test notification from SoundWave Admin!',
                notification_type='system',
                priority='low',
                is_sent=True,
                sent_count=result.get('success_count', 0)
            )

        return JsonResponse(result)

    except Exception as e:
        logger.error(f"Error sending test notification: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_GET
def notification_preferences(request):
    """Get current user's notification preferences"""
    try:
        prefs, created = NotificationPreference.objects.get_or_create(user=request.user)
        return JsonResponse({
            'success': True,
            'preferences': {
                'orders_enabled': prefs.orders_enabled,
                'payments_enabled': prefs.payments_enabled,
                'customers_enabled': prefs.customers_enabled,
                'inventory_enabled': prefs.inventory_enabled,
                'products_enabled': prefs.products_enabled,
                'installations_enabled': prefs.installations_enabled,
                'system_enabled': prefs.system_enabled,
                'email_enabled': prefs.email_enabled,
                'push_enabled': prefs.push_enabled,
            }
        })
    except Exception as e:
        logger.error(f"Error fetching notification preferences: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@staff_member_required
@require_POST
def update_notification_preferences(request):
    """Update current user's notification preferences"""
    try:
        data = json.loads(request.body)
        prefs, created = NotificationPreference.objects.get_or_create(user=request.user)

        # Update preferences
        for field in ['orders_enabled', 'payments_enabled', 'customers_enabled',
                     'inventory_enabled', 'products_enabled', 'installations_enabled',
                     'system_enabled', 'email_enabled', 'push_enabled']:
            if field in data:
                setattr(prefs, field, bool(data[field]))

        prefs.save()

        return JsonResponse({
            'success': True,
            'message': 'Preferences updated successfully'
        })
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON'}, status=400)
    except Exception as e:
        logger.error(f"Error updating notification preferences: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@require_POST
@csrf_exempt
def firebase_webhook(request):
    """Webhook endpoint for Firebase notifications.

    Requires the shared secret in the X-Webhook-Secret header (FIREBASE_WEBHOOK_SECRET).
    With no secret configured the endpoint is disabled (403), so it is never open by default.
    """
    import hmac
    from django.conf import settings

    secret = getattr(settings, 'FIREBASE_WEBHOOK_SECRET', '')
    provided = request.headers.get('X-Webhook-Secret', '')
    if not secret or not hmac.compare_digest(provided.encode(), secret.encode()):
        return JsonResponse({'success': False, 'error': 'Forbidden'}, status=403)
    try:
        data = json.loads(request.body)
        logger.info("Firebase webhook received (%d keys)", len(data) if hasattr(data, '__len__') else 0)
        return JsonResponse({'success': True})
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON'}, status=400)
    except Exception:
        logger.exception("Error processing Firebase webhook")
        return JsonResponse({'success': False, 'error': 'Internal error'}, status=500)


# Import timezone here to avoid circular import
from django.utils import timezone
