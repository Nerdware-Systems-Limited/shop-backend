importScripts('https://www.gstatic.com/firebasejs/9.23.0/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/9.23.0/firebase-messaging-compat.js');

const firebaseConfig = {
    apiKey: "{{ FIREBASE_CONFIG.apiKey|escapejs }}",
    authDomain: "{{ FIREBASE_CONFIG.authDomain|escapejs }}",
    projectId: "{{ FIREBASE_CONFIG.projectId|escapejs }}",
    storageBucket: "{{ FIREBASE_CONFIG.storageBucket|escapejs }}",
    messagingSenderId: "{{ FIREBASE_CONFIG.messagingSenderId|escapejs }}",
    appId: "{{ FIREBASE_CONFIG.appId|escapejs }}"
};

firebase.initializeApp(firebaseConfig);
const messaging = firebase.messaging();

// Pushes are data-only (see send_multicast_notification), so the SDK shows nothing on its own and
// this is the only place a notification is created. `tag` also collapses any accidental repeat.
messaging.onBackgroundMessage(function(payload) {
    const data = payload.data || {};
    const title = data.title || (payload.notification && payload.notification.title) || 'SoundWave Admin';
    const body = data.body || (payload.notification && payload.notification.body) || '';
    return self.registration.showNotification(title, {
        body: body,
        icon: '/static/img/notification-icon.png',
        tag: data.notification_id || 'default',
        data: data,
        requireInteraction: data.priority === 'urgent'
    });
});

self.addEventListener('notificationclick', function(event) {
    event.notification.close();
    const link = (event.notification.data && event.notification.data.link) || '/admin/';
    const notificationId = event.notification.data && event.notification.data.notification_id;

    if (notificationId) {
        fetch('/notifications/api/notifications/' + notificationId + '/read/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin'
        }).catch(function() {});
    }

    event.waitUntil(
        clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function(clientList) {
            for (var i = 0; i < clientList.length; i++) {
                var client = clientList[i];
                if (client.url.includes('/admin/') && 'focus' in client) {
                    client.focus();
                    client.navigate(link);
                    return;
                }
            }
            if (clients.openWindow) { return clients.openWindow(link); }
        })
    );
});