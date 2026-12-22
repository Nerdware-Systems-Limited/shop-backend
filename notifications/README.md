# Firebase Push Notifications for Django Admin with Jazzmin

This module provides a complete Firebase Cloud Messaging integration for Django admin dashboards, optimized with django-jazzmin for a beautiful, modern UI.

## Features

- **Firebase Cloud Messaging Integration**: Send push notifications to admin users
- **Jazzmin UI Optimized**: Beautiful admin interface with custom templates and styling
- **Multi-Device Support**: Register and manage device tokens for Web, iOS, and Android
- **Notification Management**: Track, filter, and manage all admin notifications
- **Priority Levels**: Support for Low, Medium, High, and Urgent notifications
- **Notification Types**: Pre-configured for Orders, Payments, Customers, Inventory, Products, Installations
- **Real-time Updates**: Foreground and background push notification support
- **Celery Integration**: Background tasks for notification delivery and cleanup

## Installation

### 1. Install Dependencies

```bash
pip install firebase-admin
```

### 2. Add App to Settings

Add `'notifications'` to `INSTALLED_APPS` in your `settings.py`:

```python
INSTALLED_APPS = [
    # ... existing apps ...
    'notifications',
]
```

### 3. Add to URL Configuration

Update your `urls.py`:

```python
from django.urls import path, include

urlpatterns = [
    # ... existing patterns ...
    path('admin/notifications/', include('notifications.urls')),
]
```

### 4. Configure Firebase

Place your Firebase service account JSON file in your project root and add to `settings.py`:

```python
FIREBASE_CREDENTIALS_PATH = BASE_DIR / 'your-firebase-credentials.json'
FIREBASE_VAPID_KEY = 'your-vapid-key'
```

### 5. Update Jazzmin Settings

Add notification icons and links to your `JAZZMIN_SETTINGS`:

```python
JAZZMIN_SETTINGS = {
    # Add to icons dict
    "icons": {
        "notifications.DeviceToken": "fas fa-mobile-alt",
        "notifications.AdminNotification": "fas fa-bell",
        "notifications.NotificationPreference": "fas fa-sliders-h",
    },

    # Add custom links
    "custom_links": {
        "notifications": [
            {
                "name": "Notification Center",
                "url": "admin:notifications_adminnotification_changelist",
                "icon": "fas fa-bell",
            },
        ],
    },
}
```

### 6. Run Migrations

```bash
python manage.py makemigrations notifications
python manage.py migrate
```

## Usage

### Basic Notification Sending

```python
from notifications.services import send_admin_notification

send_admin_notification(
    title="New Order",
    body="Order #1234 has been placed",
    notification_type="order",
    priority="high",
    link="/admin/orders/order/1234/change/"
)
```

### Using Mixins in Admin Classes

```python
from notifications.mixins import OrderNotificationMixin

class OrderAdmin(OrderNotificationMixin, admin.ModelAdmin):
    list_display = ['order_number', 'customer', 'status']
    # Notifications are sent automatically on add/change
```

### Integration Helper Functions

```python
from notifications.integration import (
    notify_order_created,
    notify_payment_received,
    notify_low_stock,
    notify_new_customer,
)

# In your views or signals
notify_order_created(order, request)
notify_payment_received(payment)
```

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/device/register/` | POST | Register a device token |
| `/api/device/unregister/` | POST | Unregister a device token |
| `/api/notifications/` | GET | Get notifications list |
| `/api/notifications/{id}/read/` | POST | Mark notification as read |
| `/api/notifications/read-all/` | POST | Mark all as read |
| `/api/notifications/test/` | POST | Send test notification |
| `/api/preferences/` | GET | Get user preferences |
| `/api/preferences/update/` | POST | Update preferences |

## Frontend Integration

### 1. Add Firebase SDK to Admin Templates

Add to your `templates/admin/base.html`:

```html
<!-- Firebase SDK -->
<script src="https://www.gstatic.com/firebasejs/9.0.0/firebase-app-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/9.0.0/firebase-messaging-compat.js"></script>

<!-- Notification CSS/JS -->
<link rel="stylesheet" href="{% static 'notifications/css/admin_notifications.css' %}">
<script src="{% static 'notifications/js/admin_notifications.js' %}"></script>

<!-- Firebase Config -->
<script>
    window.FIREBASE_CONFIG = {
        apiKey: "{{ FIREBASE_CONFIG.apiKey }}",
        authDomain: "{{ FIREBASE_CONFIG.authDomain }}",
        projectId: "{{ FIREBASE_CONFIG.projectId }}",
        storageBucket: "{{ FIREBASE_CONFIG.storageBucket }}",
        messagingSenderId: "{{ FIREBASE_CONFIG.messagingSenderId }}",
        appId: "{{ FIREBASE_CONFIG.appId }}"
    };
    window.FIREBASE_VAPID_KEY = "{{ FIREBASE_VAPID_KEY }}";
</script>
```

### 2. Service Worker

Place `firebase-messaging-sw.js` in your static root:

```javascript
// firebase-messaging-sw.js
importScripts('https://www.gstatic.com/firebasejs/9.0.0/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/9.0.0/firebase-messaging-compat.js');

firebase.initializeApp({
    // Your config here
});

const messaging = firebase.messaging();

messaging.onBackgroundMessage(function(payload) {
    self.registration.showNotification(payload.notification.title, {
        body: payload.notification.body,
        icon: payload.notification.icon
    });
});
```

## Celery Tasks

Add to your `celery.py`:

```python
app.conf.beat_schedule = {
    'cleanup-old-notifications': {
        'task': 'notifications.tasks.cleanup_old_notifications',
        'schedule': crontab(hour=3, minute=0),
    },
}
```

## Models

### DeviceToken
- `user`: Associated Django user
- `token`: Firebase device token
- `device_type`: web, ios, or android
- `is_active`: Token active status

### AdminNotification
- `title`: Notification title
- `message`: Notification body
- `notification_type`: order, payment, customer, etc.
- `priority`: low, medium, high, urgent
- `is_read`: Read status
- `is_sent`: Sent status
- `link`: Related object URL

### NotificationPreference
- Per-user notification settings for each type
- Push and email channel toggles

## Security

- All endpoints require staff authentication
- Tokens are user-scoped
- CSRF protection on all POST requests
- Rate limiting recommended

## Troubleshooting

### Notifications Not Sending
1. Check Firebase credentials path is correct
2. Verify VAPID key is configured
3. Ensure device tokens are registered and active
4. Check Django logs for errors

### Permission Denied
1. Ensure user is staff (`is_staff=True`)
2. Check device token is active
3. Verify CSRF token is included in requests

## License

MIT License - See LICENSE file for details
