# notifications/signals.py
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User


@receiver(post_save, sender=User)
def notify_new_user_registered(sender, instance, created, **kwargs):
    """Fire an admin notification whenever a new User row is created."""
    if not created:
        return

    # Avoid circular import — import inside the handler
    from .services import send_admin_notification

    send_admin_notification(
        title=f"New User Registered — {instance.username}",
        body=(
            f"Username: {instance.username}\n"
            f"Email: {instance.email or 'not provided'}\n"
            f"Staff: {'Yes' if instance.is_staff else 'No'}"
        ),
        notification_type="customer",
        priority="medium",
        link=f"/admin/auth/user/{instance.pk}/change/",
    )