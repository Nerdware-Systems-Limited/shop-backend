import types
from datetime import date

from django.apps import apps
from django.contrib import admin
from django.core.cache import cache
from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

Customer = apps.get_model('customers', 'Customer')
Order = apps.get_model('orders', 'Order')
Product = apps.get_model('products', 'Product')

CACHE_KEY = 'dashboard_stats'
CACHE_SECONDS = 300          # short: new orders should show up within minutes
MONTHS = 6
# Orders in these states never became revenue.
EXCLUDED_STATUSES = ('cancelled', 'refunded')


def _month_starts(n=MONTHS):
    """First day of each of the last `n` calendar months, oldest first (no 30-day drift)."""
    today = timezone.localdate()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def get_monthly_sales_data():
    """Sales per calendar month in one grouped query (was one query per month)."""
    starts = _month_starts()
    rows = (
        Order.objects
        .filter(created_at__date__gte=starts[0])
        .exclude(status__in=EXCLUDED_STATUSES)
        .annotate(month=TruncMonth('created_at'))
        .values('month')
        .annotate(total=Sum('total'))
    )
    by_month = {(r['month'].year, r['month'].month): float(r['total'] or 0) for r in rows}
    return [
        {'month': d.strftime('%b %Y'), 'sales': by_month.get((d.year, d.month), 0.0)}
        for d in starts
    ]


def get_dashboard_stats():
    stats = cache.get(CACHE_KEY)
    if stats is None:
        monthly = get_monthly_sales_data()
        stats = {
            'total_customers': Customer.objects.count(),
            'total_orders': Order.objects.count(),
            'total_products': Product.objects.count(),
            'monthly_sales': monthly,
            'sales_total': sum(m['sales'] for m in monthly),
        }
        cache.set(CACHE_KEY, stats, timeout=CACHE_SECONDS)
    return stats


def render_plot(data):
    """Plotly spec as a plain dict (the template emits it with json_script and themes it client-side)."""
    return {
        'data': [{
            'type': 'bar',
            'x': [d['month'] for d in data],
            'y': [d['sales'] for d in data],
            'hovertemplate': '%{x}<br>KES %{y:,.0f}<extra></extra>',
        }],
        'layout': {'plot_bgcolor': 'rgba(0,0,0,0)', 'paper_bgcolor': 'rgba(0,0,0,0)'},
    }


# Wrap the default site's index on the *instance* (not AdminSite.__class__, which would leak into
# any other AdminSite). Admin URLs are built after apps load, so they pick this up.
_original_index = admin.site.index


def _custom_index(self, request, extra_context=None):
    extra_context = dict(extra_context or {})
    # Only staff who can see orders get the business KPIs.
    if request.user.has_perm('orders.view_order'):
        stats = get_dashboard_stats()
        extra_context.update({
            'stats': stats,
            'sales_plot': render_plot(stats['monthly_sales']),
        })
    return _original_index(request, extra_context)


admin.site.index = types.MethodType(_custom_index, admin.site)
