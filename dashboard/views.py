# views.py
# Dashboard stat helpers live in admin.py (where the monkey-patch also lives).
# Import them here if any dashboard URL views need them directly.

from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render

from .admin import get_dashboard_stats, render_plot   # noqa: F401  (re-exported for views)


@staff_member_required
def dashboard_view(request):
    """Optional: standalone dashboard page at /admin/dashboard/"""
    stats = get_dashboard_stats()
    context = {
        'stats': stats,
        'sales_plot': render_plot(stats['monthly_sales']),
        'title': 'Analytics Dashboard',
    }
    return render(request, 'admin/dashboard.html', context)