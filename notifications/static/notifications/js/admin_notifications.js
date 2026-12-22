/* =============================================
   Admin Notification JS — notifications.js
   Polls every 30s, shows bell badge + toasts
   ============================================= */

(function () {
    'use strict';

    /* ── Config ─────────────────────────────── */
    const POLL_INTERVAL   = 30000;   // 30 seconds
    const API_LIST        = '/notifications/api/notifications/?limit=15';
    const API_READ        = (id) => `/notifications/api/notifications/${id}/read/`;
    const API_READ_ALL    = '/notifications/api/notifications/read-all/';

    /* ── State ───────────────────────────────── */
    let knownIds       = new Set();   // IDs we've already seen
    let panelOpen      = false;
    let toastContainer = null;

    /* ── CSRF helper ─────────────────────────── */
    function getCsrf() {
        const m = document.cookie.match(/csrftoken=([^;]+)/);
        return m ? m[1] : '';
    }

    function post(url) {
        return fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCsrf(), 'Content-Type': 'application/json' },
            credentials: 'same-origin',
        });
    }

    /* ── Badge ───────────────────────────────── */
    function setBadge(count) {
        const badge = document.getElementById('notification-badge');
        if (!badge) return;
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : count;
            badge.style.display = 'flex';
        } else {
            badge.style.display = 'none';
        }
    }

    /* ── Time helper ─────────────────────────── */
    function timeAgo(iso) {
        const diff = Math.floor((Date.now() - new Date(iso)) / 1000);
        if (diff < 60)   return 'just now';
        if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
        if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
        return Math.floor(diff / 86400) + 'd ago';
    }

    /* ── Render panel list ───────────────────── */
    function renderList(notifications) {
        const list = document.getElementById('notification-list');
        if (!list) return;

        if (!notifications.length) {
            list.innerHTML = '<div class="notif-empty"><i class="fas fa-bell-slash"></i><br>No notifications</div>';
            return;
        }

        list.innerHTML = notifications.map(n => {
            const unreadClass = n.is_read ? '' : ' unread';
            const href = n.link || '#';
            return `
            <a class="notif-item${unreadClass}"
               href="${href}"
               data-id="${n.id}"
               onclick="handleNotifClick(event, ${n.id}, '${href}')">
                <div class="notif-dot ${n.priority}"></div>
                <div class="notif-body">
                    <div class="notif-title">${escHtml(n.title)}</div>
                    <div class="notif-message">${escHtml(n.message)}</div>
                    <div class="notif-time">${timeAgo(n.created_at)}</div>
                </div>
            </a>`;
        }).join('');
    }

    /* ── Show toast ──────────────────────────── */
    function showToast(notif) {
        if (!toastContainer) {
            toastContainer = document.createElement('div');
            toastContainer.id = 'notif-toast-container';
            document.body.appendChild(toastContainer);
        }

        const toast = document.createElement('div');
        toast.className = 'notif-toast';
        toast.innerHTML = `
            <div class="toast-icon ${notif.priority}">
                <i class="fas ${typeIcon(notif.type)}"></i>
            </div>
            <div class="toast-content">
                <div class="toast-title">${escHtml(notif.title)}</div>
                <div class="toast-message">${escHtml(notif.message)}</div>
            </div>
            <button class="toast-close" onclick="this.parentElement.remove()">×</button>`;

        if (notif.link) {
            toast.addEventListener('click', (e) => {
                if (e.target.classList.contains('toast-close')) return;
                post(API_READ(notif.id)).catch(() => {});
                window.location.href = notif.link;
            });
        }

        toastContainer.appendChild(toast);

        // ── AUTO-DISMISS DURATION ── change the number below (milliseconds)
        // 4000 = 4s  |  6000 = 6s  |  10000 = 10s  |  0 = never auto-dismiss
        setTimeout(() => {
            toast.style.animation = 'toastOut 0.35s ease forwards';
            setTimeout(() => toast.remove(), 350);
        }, 15000);
    }

    /* ── Poll ────────────────────────────────── */
    function poll() {
        fetch(API_LIST, { credentials: 'same-origin' })
            .then(r => r.json())
            .then(data => {
                if (!data.success) return;

                setBadge(data.unread_count);

                // Find truly new notifications (not seen before)
                // String ids: FCM payloads carry ids as strings, the API as numbers
                const newOnes = data.notifications.filter(n => !knownIds.has(String(n.id)));
                newOnes.forEach(n => knownIds.add(String(n.id)));

                // Show toasts only for unread new ones (skip on first load)
                // When push is enabled and the tab is hidden, the service worker already showed a native
                // notification for these; toasting them as well would be a second pop-up. The badge still counts.
                const shownNatively = document.hidden && window.Notification && Notification.permission === 'granted';
                if (knownIds.size > newOnes.length) {   // not first load
                    if (!shownNatively) newOnes.filter(n => !n.is_read).forEach(showToast);
                } else {
                    // First load — just seed knownIds silently
                }

                // Refresh panel if it's open
                if (panelOpen) renderList(data.notifications);
            })
            .catch(() => { /* network error — silently skip */ });
    }

    /* ── Toggle panel ────────────────────────── */
    window.toggleNotificationPanel = function () {
        const panel = document.getElementById('notification-panel');
        if (!panel) return;
        panelOpen = !panelOpen;
        panel.style.display = panelOpen ? 'flex' : 'none';

        if (panelOpen) {
            fetch(API_LIST, { credentials: 'same-origin' })
                .then(r => r.json())
                .then(data => {
                    if (data.success) renderList(data.notifications);
                });
        }
    };
    window.showToastPublic = showToast;
    window.pollNotificationsNow = poll;
    /* ── Click notification item ─────────────── */
    window.handleNotifClick = function (e, id, href) {
        e.preventDefault();
        post(API_READ(id))
            .then(() => {
                const el = document.querySelector(`.notif-item[data-id="${id}"]`);
                if (el) el.classList.remove('unread');
                // Decrement badge
                const badge = document.getElementById('notification-badge');
                if (badge) {
                    const cur = parseInt(badge.textContent) || 0;
                    setBadge(Math.max(0, cur - 1));
                }
            })
            .catch(() => {})
            .finally(() => {
                if (href && href !== '#') window.location.href = href;
            });
    };

    /* ── Mark all read ───────────────────────── */
    window.markAllRead = function () {
        post(API_READ_ALL)
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    setBadge(0);
                    document.querySelectorAll('.notif-item.unread')
                        .forEach(el => el.classList.remove('unread'));
                }
            })
            .catch(() => {});
    };

    /* ── Close panel on outside click ───────── */
    document.addEventListener('click', function (e) {
        const container = document.getElementById('notification-bell-container');
        if (container && !container.contains(e.target) && panelOpen) {
            panelOpen = false;
            const panel = document.getElementById('notification-panel');
            if (panel) panel.style.display = 'none';
        }
    });

    /* ── Helpers ─────────────────────────────── */
    function escHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function typeIcon(type) {
        const icons = {
            order:        'fa-shopping-cart',
            payment:      'fa-money-bill-wave',
            customer:     'fa-user',
            inventory:    'fa-warehouse',
            product:      'fa-box',
            installation: 'fa-tools',
            system:       'fa-cog',
            alert:        'fa-exclamation-triangle',
        };
        return icons[type] || 'fa-bell';
    }

    /* ── Boot ────────────────────────────────── */
    document.addEventListener('DOMContentLoaded', function () {
        poll();                                    // immediate first fetch
        setInterval(poll, POLL_INTERVAL);          // then every 30s
    });

})();