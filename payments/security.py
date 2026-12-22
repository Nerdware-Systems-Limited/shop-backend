"""Authentication helpers for the public M-Pesa webhook endpoints.

Safaricom does not sign callbacks, so we authenticate them with a shared secret
appended to the callback URL we register (``?token=...``) and, optionally, an IP
allowlist. Set ``MPESA_WEBHOOK_SECRET`` (and ``MPESA_ALLOWED_IPS``) in the env.
"""
import functools
import hmac
import logging
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.conf import settings
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def signed_callback_url(url):
    """Append the webhook secret to a callback URL we hand to Safaricom."""
    secret = getattr(settings, 'MPESA_WEBHOOK_SECRET', '')
    if not secret or not url:
        return url
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != 'token']
    query.append(('token', secret))
    return urlunparse(parts._replace(query=urlencode(query)))


def _client_ip(request):
    if getattr(settings, 'MPESA_TRUST_X_FORWARDED_FOR', False):
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def webhook_is_authentic(request):
    secret = getattr(settings, 'MPESA_WEBHOOK_SECRET', '')
    if not secret:
        # Fail closed in production; allow in DEBUG so local sandbox testing works.
        return bool(settings.DEBUG)
    supplied = request.GET.get('token', '')
    if not hmac.compare_digest(supplied.encode(), secret.encode()):
        return False
    allowed = getattr(settings, 'MPESA_ALLOWED_IPS', [])
    return not allowed or _client_ip(request) in allowed


def mpesa_webhook_guard(view):
    """Reject webhook requests that do not carry the shared secret."""
    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        if not webhook_is_authentic(request):
            logger.warning("Rejected unauthenticated M-Pesa webhook from %s", _client_ip(request))
            return JsonResponse({'ResultCode': 1, 'ResultDesc': 'Forbidden'}, status=403)
        return view(request, *args, **kwargs)
    return wrapper
