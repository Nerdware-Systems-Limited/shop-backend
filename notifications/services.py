"""
Firebase Cloud Messaging Service for Django Admin Push Notifications
Simple, clean architecture for sending push notifications to admin users

## ToDO 
- check if firebase_admin is already initialized before trying to initialize again
- Add support for sending notifications to specific user groups or roles
- Implement retry logic for failed notifications
- Add support for scheduling notifications to be sent at a later time
"""

import firebase_admin
from firebase_admin import credentials, messaging
from django.conf import settings
import logging
import json
from pathlib import Path

logger = logging.getLogger(__name__)


class FirebaseService:
    """Service class for Firebase Cloud Messaging operations"""

    _instance = None
    _initialized = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not FirebaseService._initialized:
            self._initialize_firebase()
            FirebaseService._initialized = True

    def _initialize_firebase(self):
        """Initialize Firebase Admin SDK"""
        try:
            # Check if Firebase is already initialized
            if firebase_admin._apps:
                logger.info("Firebase already initialized")
                return

            # Get Firebase credentials path from settings
            creds_path = getattr(settings, 'FIREBASE_CREDENTIALS_PATH', None)

            if creds_path:
                # Handle both Path object and string
                if isinstance(creds_path, Path):
                    creds_path = str(creds_path)

                if Path(creds_path).exists():
                    creds = credentials.Certificate(creds_path)
                    firebase_admin.initialize_app(creds)
                    logger.info(f"Firebase initialized with credentials from: {creds_path}")
                    return

            # Try to initialize from environment variable or default
            default_creds_path = Path(settings.BASE_DIR) / 'soundwaveaudio-741e9-firebase-adminsdk-fbsvc-26717ecd69.json'
            if default_creds_path.exists():
                creds = credentials.Certificate(str(default_creds_path))
                firebase_admin.initialize_app(creds)
                # logger.info(f"Firebase initialized with default credentials: {default_creds_path}")
                return

            logger.warning("Firebase credentials not found. Push notifications will be disabled.")

        except Exception as e:
            logger.error(f"Failed to initialize Firebase: {str(e)}")
            FirebaseService._initialized = False

    def is_available(self):
        """Check if Firebase is properly initialized"""
        return bool(firebase_admin._apps)

    def send_notification(self, token: str, title: str, body: str, data: dict = None, icon: str = None, link: str = None) -> dict:
        """
        Send a push notification to a single device

        Args:
            token: Firebase device token
            title: Notification title
            body: Notification body text
            data: Optional data payload
            icon: Optional icon URL
            link: Optional link to open on click

        Returns:
            dict with success status and message_id or error
        """
        if not self.is_available():
            return {'success': False, 'error': 'Firebase not initialized'}

        try:
            # Build notification message
            notification = messaging.Notification(
                title=title,
                body=body,
                image=icon
            )

            # Build android config for better display
            android_config = messaging.AndroidConfig(
                priority='high',
                notification=messaging.AndroidNotification(
                    icon=icon or 'ic_notification',
                    channel_id='admin_notifications',
                    default_vibrate_timings=True,
                    default_sound=True,
                    default_light_settings=True,
                )
            )

            # Build web config
            web_config = messaging.WebpushConfig(
                fcm_options=messaging.WebpushFCMOptions(
                    link=link or settings.SITE_URL
                ),
                headers={
                    'Urgency': 'high'
                }
            )

            # Construct message
            message = messaging.Message(
                notification=notification,
                token=token,
                data={k: str(v) for k, v in (data or {}).items()},  # all values must be strings
                android=android_config,
                webpush=web_config
            )

            # Send message
            response = messaging.send(message)
            logger.info(f"Successfully sent notification: {response}")

            return {
                'success': True,
                'message_id': response,
                'token': token
            }

        except firebase_admin.exceptions.FirebaseError as e:
            logger.error(f"Firebase error sending notification: {str(e)}")
            return {'success': False, 'error': str(e)}

        except Exception as e:
            logger.error(f"Unexpected error sending notification: {str(e)}")
            return {'success': False, 'error': str(e)}

    def send_multicast_notification(self, tokens: list, title: str, body: str, data: dict = None) -> dict:
        if not self.is_available():
            return {'success': False, 'error': 'Firebase not initialized'}

        if not tokens:
            return {'success': False, 'error': 'No tokens provided'}

        try:
            # Data-only on purpose. With a `notification` payload the Firebase service-worker SDK
            # shows its own notification AND then calls our onBackgroundMessage handler, which shows
            # another one: two pop-ups per event. The service worker builds the one notification
            # from title/body below.
            payload = {k: str(v) for k, v in (data or {}).items()}  # all values must be strings
            payload.update({'title': title, 'body': body})

            # firebase_admin >= 6.x uses MulticastMessage + send_each_for_multicast
            message = messaging.MulticastMessage(
                tokens=tokens,
                data=payload,
                webpush=messaging.WebpushConfig(headers={'Urgency': 'high'}),
            )
            logger.info(f"Sending to {len(tokens)} tokens: {tokens[:1]}...") 
            response = messaging.send_each_for_multicast(message)  # <-- renamed in v6+
            logger.info(f"FCM response: success={response.success_count}, fail={response.failure_count}")
            dead_tokens = []
            for i, r in enumerate(response.responses):
                if not r.success:
                    logger.error(f"Token {i} failed: {r.exception}")
                    # Token is permanently invalid (app uninstalled / permission revoked): stop retrying it
                    if isinstance(r.exception, (messaging.UnregisteredError, messaging.SenderIdMismatchError)):
                        dead_tokens.append(tokens[i])
            if dead_tokens:
                from notifications.models import DeviceToken
                DeviceToken.objects.filter(token__in=dead_tokens).update(is_active=False)
                logger.info(f"Deactivated {len(dead_tokens)} dead device token(s)")

            return {
                'success': True,
                'success_count': response.success_count,
                'failure_count': response.failure_count,
                'responses': [
                    {'success': r.success, 'error': r.exception.message if r.exception else None}
                    for r in response.responses
                ]
            }

        except firebase_admin.exceptions.FirebaseError as e:
            logger.error(f"Firebase error sending multicast notification: {str(e)}")
            return {'success': False, 'error': str(e)}

        except Exception as e:
            logger.error(f"Unexpected error sending multicast notification: {str(e)}")
            return {'success': False, 'error': str(e)}
    def subscribe_to_topic(self, tokens: list, topic: str) -> dict:
        """
        Subscribe devices to a Firebase topic

        Args:
            tokens: List of device tokens
            topic: Topic name to subscribe to

        Returns:
            dict with success status
        """
        if not self.is_available():
            return {'success': False, 'error': 'Firebase not initialized'}

        try:
            response = messaging.subscribe_to_topic(tokens, topic)
            return {
                'success': True,
                'success_count': response.success_count,
                'failure_count': response.failure_count
            }
        except Exception as e:
            logger.error(f"Error subscribing to topic: {str(e)}")
            return {'success': False, 'error': str(e)}

    def unsubscribe_from_topic(self, tokens: list, topic: str) -> dict:
        """
        Unsubscribe devices from a Firebase topic

        Args:
            tokens: List of device tokens
            topic: Topic name to unsubscribe from

        Returns:
            dict with success status
        """
        if not self.is_available():
            return {'success': False, 'error': 'Firebase not initialized'}

        try:
            response = messaging.unsubscribe_from_topic(tokens, topic)
            return {
                'success': True,
                'success_count': response.success_count,
                'failure_count': response.failure_count
            }
        except Exception as e:
            logger.error(f"Error unsubscribing from topic: {str(e)}")
            return {'success': False, 'error': str(e)}


# Singleton instance
firebase_service = FirebaseService()


def send_admin_notification(title: str, body: str, notification_type: str = 'system',
                            priority: str = 'medium', link: str = None, data: dict = None):
    """
    Convenience function to send notification to all admin users

    Args:
        title: Notification title
        body: Notification body
        notification_type: Type of notification (order, payment, etc.)
        priority: Priority level (low, medium, high, urgent)
        link: Optional link to include in notification
        data: Optional additional data

    Returns:
        dict with sending results
    """
    from notifications.models import DeviceToken, AdminNotification, PREFERENCE_FIELD_BY_TYPE
    from django.contrib.auth.models import User
    from django.db.models import Q

    # Active admin device tokens, minus admins who switched off push or this notification type.
    # Admins without a preference row get everything (the exclude() ignores NULL joins).
    admin_users = User.objects.filter(is_staff=True, is_active=True)
    opted_out = Q(user__notification_preferences__push_enabled=False)
    pref_field = PREFERENCE_FIELD_BY_TYPE.get(notification_type)
    if pref_field:
        opted_out |= Q(**{f'user__notification_preferences__{pref_field}': False})
    tokens = list(DeviceToken.objects.filter(
        user__in=admin_users,
        is_active=True
    ).exclude(opted_out).values_list('token', flat=True))

    # Create notification record
    notification = AdminNotification.objects.create(
        title=title,
        message=body,
        notification_type=notification_type,
        priority=priority,
        link=link
    )

    if not tokens:
        logger.info("No admin device tokens found, notification saved but not pushed")
        return {'success': False, 'error': 'No tokens', 'notification_id': notification.id}

    # Prepare data payload
    payload = {
        'type': notification_type,
        'priority': priority,
        'notification_id': str(notification.id),
        # The service worker and foreground handler read this to open the right admin page
        **({'link': link} if link else {}),
        **(data or {})
    }

    # Send to all tokens
    result = firebase_service.send_multicast_notification(tokens, title, body, payload)

    if result.get('success'):
        notification.is_sent = True
        notification.sent_count = result.get('success_count', 0)
        notification.save(update_fields=['is_sent', 'sent_count'])

    return result
