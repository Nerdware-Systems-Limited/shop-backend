#!/usr/bin/env bash
# Start a worker that consumes EVERY queue tasks are routed to (see CELERY_TASK_ROUTES in settings.py).
# Running `-Q orders` alone leaves customers/payments/inventory/products/notifications tasks unprocessed.
# Beat (scheduler) runs separately:  celery -A backend beat -l info
exec celery -A backend worker -l info -P solo \
  -Q celery,orders,customers,payments,inventory,products,notifications,chatbot "$@"
