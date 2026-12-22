import logging
from datetime import timedelta

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.utils import timezone

from .models import AdminNotification

logger = logging.getLogger(__name__)

RETENTION_DAYS = 90


@shared_task
def cleanup_old_notifications(days=RETENTION_DAYS):
    """Delete admin notifications older than ``days`` that every active admin has read (scheduled daily by Celery Beat)."""
    staff = Q(is_staff=True, is_active=True)
    staff_count = get_user_model().objects.filter(staff).count()
    if not staff_count:
        return "Deleted 0 notifications"

    cutoff = timezone.now() - timedelta(days=days)
    fully_read = (
        AdminNotification.objects
        .filter(created_at__lt=cutoff)
        .annotate(read_by=Count('reads', filter=Q(reads__user__is_staff=True, reads__user__is_active=True)))
        .filter(read_by__gte=staff_count)
    )
    _, per_model = AdminNotification.objects.filter(pk__in=fully_read.values('pk')).delete()
    deleted = per_model.get('notifications.AdminNotification', 0)  # delete() also counts cascaded read rows
    logger.info("Deleted %s fully-read admin notifications older than %s days", deleted, days)
    return f"Deleted {deleted} notifications"
