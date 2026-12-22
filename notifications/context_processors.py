from django.conf import settings
from .models import AdminNotification

def unread_notification_count(request):
    ctx = {
        'unread_notification_count': 0,
        'FIREBASE_CONFIG': getattr(settings, 'FIREBASE_CONFIG', {}),
        'FIREBASE_VAPID_KEY': getattr(settings, 'FIREBASE_VAPID_KEY', ''),
    }
    if hasattr(request, 'user') and request.user.is_authenticated and request.user.is_staff:
        try:
            ctx['unread_notification_count'] = (
                AdminNotification.objects.visible_to(request.user).unread_for(request.user).count()
            )
        except Exception:
            pass
    return ctx