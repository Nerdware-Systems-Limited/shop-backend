import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


def backfill_reads(apps, schema_editor):
    """Notifications that were read under the old global flag count as read for every current admin."""
    AdminNotification = apps.get_model('notifications', 'AdminNotification')
    NotificationRead = apps.get_model('notifications', 'NotificationRead')
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))

    staff_ids = list(User.objects.filter(is_staff=True, is_active=True).values_list('pk', flat=True))
    if not staff_ids:
        return

    batch = []
    for notification_id, read_at in AdminNotification.objects.filter(is_read=True).values_list('pk', 'read_at').iterator():
        for user_id in staff_ids:
            batch.append(NotificationRead(
                notification_id=notification_id,
                user_id=user_id,
                read_at=read_at or django.utils.timezone.now(),
            ))
        if len(batch) >= 2000:
            NotificationRead.objects.bulk_create(batch, ignore_conflicts=True)
            batch = []
    if batch:
        NotificationRead.objects.bulk_create(batch, ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('notifications', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='NotificationRead',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('read_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('notification', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reads', to='notifications.adminnotification')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='read_notifications', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Notification Read',
                'verbose_name_plural': 'Notification Reads',
            },
        ),
        migrations.AddConstraint(
            model_name='notificationread',
            constraint=models.UniqueConstraint(fields=('notification', 'user'), name='unique_notification_read_per_user'),
        ),
        migrations.RunPython(backfill_reads, migrations.RunPython.noop),
        migrations.RemoveIndex(
            model_name='adminnotification',
            name='notificatio_is_read_966694_idx',
        ),
        migrations.RemoveField(model_name='adminnotification', name='is_read'),
        migrations.RemoveField(model_name='adminnotification', name='read_at'),
    ]
