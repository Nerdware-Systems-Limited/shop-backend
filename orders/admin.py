from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse, path
from django.utils import timezone
from django.http import HttpResponse
from django.shortcuts import redirect
from rangefilter.filters import DateRangeFilter

from products.admin_transfers import TransferAdminMixin

from .models import (
    Order, OrderItem, OrderStatusHistory, ShippingMethod, ShippingBranch,
    OrderReturn, ReturnItem, OrderNote, OrdersReport
)


# ============================================================
#  Inline Admins
# ============================================================

class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ['product_link', 'price', 'total']
    fields = ['product_link', 'quantity', 'price', 'discount', 'total']

    def product_link(self, obj):
        if obj.product:
            try:
                url = reverse('admin:products_product_change', args=[obj.product.id])
                return format_html('<a href="{}">{}</a>', url, obj.product.name)
            except Exception:
                return obj.product.name
        return "-"
    product_link.short_description = 'Product'

    def has_add_permission(self, request, obj=None):
        return False


class OrderStatusHistoryInline(admin.TabularInline):
    model = OrderStatusHistory
    extra = 0
    readonly_fields = ['old_status', 'new_status', 'changed_by', 'created_at']
    fields = ['old_status', 'new_status', 'changed_by', 'notes', 'created_at']

    def has_add_permission(self, request, obj=None):
        return False


class OrderNoteInline(admin.TabularInline):
    model = OrderNote
    extra = 1
    fields = ['user', 'note', 'is_customer_visible']


class ReturnItemInline(admin.TabularInline):
    model = ReturnItem
    extra = 0
    readonly_fields = ['order_item', 'refund_amount']
    fields = ['order_item', 'quantity', 'condition', 'refund_amount', 'notes']


# ============================================================
#  Order Admin
# ============================================================

@admin.register(Order)
class OrderAdmin(TransferAdminMixin, admin.ModelAdmin):
    list_display = [
        'order_number', 'customer_info', 'status_badge',
        'payment_status_badge', 'total_display',
        'created_at', 'tracking_link',
        'download_pdf_btn',   # ← PDF download button in list view
        'quick_actions',
    ]

    list_filter = [
        'status', 'payment_status', 'payment_method',
        ('created_at', DateRangeFilter),
        'is_guest', 'is_gift', 'is_digital'
    ]

    search_fields = [
        'order_number', 'customer__user__email',
        'customer__user__first_name', 'customer__user__last_name',
        'tracking_number', 'guest_email'
    ]

    readonly_fields = [
        'order_number', 'created_at', 'updated_at', 'paid_at',
        'cancelled_at', 'refunded_at', 'ip_address', 'status_history_display'
    ]

    fieldsets = (
        ('Order Information', {
            'fields': ('order_number', 'status', 'payment_status', 'payment_method')
        }),
        ('Customer Information', {
            'fields': ('customer', 'is_guest', 'guest_email', 'guest_phone',
                       'guest_first_name', 'guest_last_name')
        }),
        ('Addresses', {
            'fields': ('billing_address', 'shipping_address')
        }),
        ('Financial', {
            'fields': (
                'subtotal', 'tax_amount', 'tax_rate',
                'shipping_cost', 'discount_amount', 'discount_code',
                'total', 'currency'
            )
        }),
        ('Shipping', {
            'fields': (
                'shipping_method', 'shipping_branch','carrier',
                'tracking_number', 'tracking_url',
                'estimated_delivery', 'shipped_date', 'delivered_date',
                'requires_shipping'
            )
        }),
        ('Notes & Messages', {
            'fields': ('customer_notes', 'admin_notes', 'gift_message')
        }),
        ('Flags', {
            'fields': ('is_gift', 'is_digital', 'is_recurring')
        }),
        ('Audit', {
            'fields': (
                'created_at', 'updated_at', 'paid_at',
                'cancelled_at', 'refunded_at', 'ip_address', 'user_agent'
            )
        }),
        ('Status History', {
            'fields': ('status_history_display',)
        }),
    )

    inlines = [OrderItemInline, OrderStatusHistoryInline, OrderNoteInline]

    actions = [
        'mark_as_processing', 'mark_as_shipped',
        'mark_as_delivered', 'mark_as_cancelled',
        'send_tracking_email',
        'export_as_pdf',           # ← Bulk PDF export action
        'email_receipt_to_customer',  # ← Email PDF receipt action
    ]

    list_per_page = 50

    # =========================================================
    #  CUSTOM ADMIN URLS  (single-order PDF endpoint)
    # =========================================================
    def save_model(self, request, obj, form, change):
        obj._changed_by = request.user  # ← inject user before save
        super().save_model(request, obj, form, change)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                '<int:order_id>/pdf/',
                self.admin_site.admin_view(self._single_pdf_view),
                name='orders_order_pdf',
            ),
            path(
                'bulk-pdf/',
                self.admin_site.admin_view(self._bulk_pdf_view),
                name='orders_order_bulk_pdf',
            ),
        ]
        return custom + urls   # ← default URLs first, custom appended

    def _single_pdf_view(self, request, order_id):
        """Stream a single order's PDF to the browser."""
        from .order_pdf_report import build_order_pdf
        from django.shortcuts import get_object_or_404

        order = get_object_or_404(
            Order.objects.select_related(
                'customer__user', 'billing_address', 'shipping_address',
            ).prefetch_related('items__product', 'status_history__changed_by'),
            pk=order_id,
        )
        print(order.shipping_address, order.shipping_address.__dict__)
        buffer = build_order_pdf(order)
        response = HttpResponse(buffer, content_type='application/pdf')
        response['Content-Disposition'] = (
            f'inline; filename="Order_{order.order_number}.pdf"'
        )
        return response

    def _bulk_pdf_view(self, request):
        """Zip-and-download PDFs for a comma-separated list of order IDs."""
        import zipfile
        from io import BytesIO
        from .order_pdf_report import build_order_pdf

        ids_param = request.GET.get('ids', '')
        order_ids = [int(i) for i in ids_param.split(',') if i.strip().isdigit()]

        if not order_ids:
            self.message_user(request, "No valid order IDs supplied.", level='error')
            return redirect('..')

        orders = Order.objects.filter(pk__in=order_ids).select_related(
            'customer__user', 'billing_address', 'shipping_address'
        ).prefetch_related('items__product', 'status_history__changed_by')

        zip_buf = BytesIO()
        with zipfile.ZipFile(zip_buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for order in orders:
                pdf_buf = build_order_pdf(order)
                zf.writestr(f'Order_{order.order_number}.pdf', pdf_buf.read())

        zip_buf.seek(0)
        response = HttpResponse(zip_buf, content_type='application/zip')
        response['Content-Disposition'] = 'attachment; filename="orders_export.zip"'
        return response

    # =========================================================
    #  CHANGE-FORM: inject "Download PDF" button in toolbar
    # =========================================================

    def change_view(self, request, object_id, form_url='', extra_context=None):
        extra_context = extra_context or {}
        extra_context['pdf_url'] = reverse(
            'admin:orders_order_pdf', args=[object_id]
        )
        return super().change_view(request, object_id, form_url, extra_context)

    # =========================================================
    #  DISPLAY FUNCTIONS
    # =========================================================

    def customer_info(self, obj):
        if obj.is_guest:
            return format_html('<span style="color:#888;">Guest: {}</span>', obj.guest_email)
        if not obj.customer:
            return "-"
        try:
            url  = reverse('admin:customers_customer_change', args=[obj.customer.id])
            name = f"{obj.customer.user.first_name} {obj.customer.user.last_name}"
            return format_html(
                '<a href="{}">{}<br/><small>{}</small></a>',
                url, name, obj.customer.user.email
            )
        except Exception:
            return obj.customer.user.email
    customer_info.short_description = 'Customer'

    def status_badge(self, obj):
        colors_map = {
            'pending': '#ffc107', 'processing': '#17a2b8', 'shipped': '#007bff',
            'delivered': '#28a745', 'cancelled': '#dc3545', 'refunded': '#6c757d'
        }
        return format_html(
            '<span style="background:{};color:white;padding:3px 8px;'
            'border-radius:12px;font-size:12px;">{}</span>',
            colors_map.get(obj.status, '#6c757d'),
            obj.get_status_display()
        )
    status_badge.short_description = 'Status'

    def payment_status_badge(self, obj):
        colors_map = {
            'pending': '#ffc107', 'paid': '#28a745',
            'failed': '#dc3545',  'refunded': '#6c757d'
        }
        return format_html(
            '<span style="background:{};color:white;padding:3px 8px;'
            'border-radius:12px;font-size:12px;">{}</span>',
            colors_map.get(obj.payment_status, '#6c757d'),
            obj.get_payment_status_display()
        )
    payment_status_badge.short_description = 'Payment'

    def total_display(self, obj):
        formatted_total = '{:,.2f}'.format(obj.total)
        return format_html('<strong>{} {}</strong>', obj.currency, formatted_total)
    total_display.short_description = 'Total'

    def tracking_link(self, obj):
        if not obj.tracking_number:
            return "-"
        if obj.tracking_url:
            return format_html(
                '<a href="{}" target="_blank">{}</a>',
                obj.tracking_url, obj.tracking_number
            )
        return obj.tracking_number
    tracking_link.short_description = 'Tracking'

    def status_history_display(self, obj):
        c = obj.status_history.count()
        return format_html('{} change{} recorded', c, "" if c == 1 else "s")
    status_history_display.short_description = 'Status History'

    # ── PDF download button shown in list view ────────────────────────────────
    def download_pdf_btn(self, obj):
        url = reverse('admin:orders_order_pdf', args=[obj.pk])
        return format_html(
            '<a href="{}" target="_blank" style="'
            'background:#1DB954;color:#fff;padding:4px 10px;'
            'border-radius:6px;font-size:11px;font-weight:bold;'
            'text-decoration:none;">⬇ PDF</a>',
            url
        )
    download_pdf_btn.short_description = 'Receipt'

    def quick_actions(self, obj):
        url = reverse('admin:orders_order_change', args=[obj.id])
        return format_html(
            '<a href="{}" style="padding:4px 8px;background:#007bff;'
            'color:white;border-radius:8px;font-size:12px;">Open</a>',
            url
        )
    quick_actions.short_description = 'Actions'

    # =========================================================
    #  ACTIONS
    # =========================================================

    def _move_orders(self, request, queryset, new_status, **fields):
        moved = skipped = 0
        for order in queryset:
            if not Order.transition_allowed(order.status, new_status):
                skipped += 1
                continue
            order._changed_by = request.user
            order.status = new_status
            for name, value in fields.items():
                setattr(order, name, value)
            order.save()
            moved += 1
        message = f"{moved} orders marked as {new_status}."
        if skipped:
            message += f" {skipped} cancelled or refunded orders were left unchanged."
        self.message_user(request, message)

    def mark_as_processing(self, request, queryset):
        self._move_orders(request, queryset, 'processing')
    mark_as_processing.short_description = "Mark selected as processing"

    def mark_as_shipped(self, request, queryset):
        self._move_orders(request, queryset, 'shipped', shipped_date=timezone.now())
    mark_as_shipped.short_description = "Mark selected as shipped"

    def mark_as_delivered(self, request, queryset):
        self._move_orders(request, queryset, 'delivered', delivered_date=timezone.now())
    mark_as_delivered.short_description = "Mark selected as delivered"

    def mark_as_cancelled(self, request, queryset):
        self._move_orders(request, queryset, 'cancelled')
    mark_as_cancelled.short_description = "Mark selected as cancelled (returns stock if unshipped)"

    def send_tracking_email(self, request, queryset):
        from .tasks import send_shipping_notification_email
        count = 0
        for order in queryset.filter(tracking_number__gt=''):
            send_shipping_notification_email.delay(order.id)
            count += 1
        self.message_user(request, f"Tracking emails queued for {count} orders.")
    send_tracking_email.short_description = "Send tracking email to customers"

    # ── Bulk PDF export ───────────────────────────────────────────────────────
    def export_as_pdf(self, request, queryset):
        """Download selected orders as a ZIP of individual PDFs."""
        ids = ','.join(str(o.pk) for o in queryset)
        return redirect(
            reverse('admin:orders_order_bulk_pdf') + f'?ids={ids}'
        )
    export_as_pdf.short_description = "⬇ Download selected orders as PDF (ZIP)"

    # ── Email receipt to customer ─────────────────────────────────────────────
    def email_receipt_to_customer(self, request, queryset):
        """Email the PDF receipt to each selected order's customer."""
        from .tasks import send_order_receipt_pdf_email
        count = 0
        for order in queryset:
            send_order_receipt_pdf_email.delay(order.id)
            count += 1
        self.message_user(
            request,
            f"PDF receipts queued for email to {count} customer(s)."
        )
    email_receipt_to_customer.short_description = "📧 Email PDF receipt to customer"


# ============================================================
#  Other Admins
# ============================================================

@admin.register(OrderItem)
class OrderItemAdmin(TransferAdminMixin, admin.ModelAdmin):
    list_display   = ['order_link', 'product_link', 'quantity', 'price', 'total']
    list_filter    = [('order__created_at', DateRangeFilter)]
    search_fields  = ['order__order_number', 'product__name', 'product__sku']
    readonly_fields = ['order', 'product', 'price', 'total']

    def order_link(self, obj):
        url = reverse('admin:orders_order_change', args=[obj.order.id])
        return format_html('<a href="{}">{}</a>', url, obj.order.order_number)
    order_link.short_description = 'Order'

    def product_link(self, obj):
        if obj.product:
            try:
                url = reverse('admin:products_product_change', args=[obj.product.id])
                return format_html('<a href="{}">{}</a>', url, obj.product.name)
            except Exception:
                return obj.product.name
        return "-"
    product_link.short_description = 'Product'


@admin.register(OrderReturn)
class OrderReturnAdmin(admin.ModelAdmin):
    list_display  = [
        'return_number', 'order_link', 'status_badge', 'reason',
        'refund_amount', 'requested_at'
    ]
    list_filter   = ['status', 'reason', ('requested_at', DateRangeFilter)]
    search_fields = ['return_number', 'order__order_number']
    inlines       = [ReturnItemInline]
    readonly_fields = ['return_number', 'requested_at']

    def order_link(self, obj):
        url = reverse('admin:orders_order_change', args=[obj.order.id])
        return format_html('<a href="{}">{}</a>', url, obj.order.order_number)
    order_link.short_description = 'Order'

    def status_badge(self, obj):
        colors_map = {
            'requested': '#ffc107', 'approved': '#17a2b8', 'received': '#007bff',
            'refunded': '#28a745',  'rejected': '#dc3545'
        }
        return format_html(
            '<span style="background:{};color:white;padding:3px 8px;'
            'border-radius:12px;font-size:12px;">{}</span>',
            colors_map.get(obj.status, '#6c757d'),
            obj.get_status_display()
        )
    status_badge.short_description = 'Status'


@admin.register(OrderStatusHistory)
class OrderStatusHistoryAdmin(admin.ModelAdmin):
    list_display  = ['order_link', 'old_status', 'new_status', 'changed_by', 'created_at']
    list_filter   = ['new_status', ('created_at', DateRangeFilter)]
    search_fields = ['order__order_number']
    readonly_fields = ['order', 'old_status', 'new_status', 'changed_by', 'created_at']

    def order_link(self, obj):
        url = reverse('admin:orders_order_change', args=[obj.order.id])
        return format_html('<a href="{}">{}</a>', url, obj.order.order_number)
    order_link.short_description = 'Order'

class ShippingBranchInline(admin.TabularInline):
    model = ShippingBranch
    extra = 0
    fields = [
        'branch', 'rate', 'fuel_surcharge', 'vat', 'total',
        'excess_per_kg', 'phone', 'email', 'is_active',
    ]
    show_change_link = True
 
 
#  ShippingMethodAdmin ──────────────────────────────
 
@admin.register(ShippingMethod)
class ShippingMethodAdmin(TransferAdminMixin, admin.ModelAdmin):
    autocomplete_fields = ['excluded_products']
 
    # ── List view ─────────────────────────────────────────────────────────────
    list_display = [
        'name', 'carrier', 'code', 'cost',
        'is_active', 'estimated_delivery_text',
        'free_shipping_threshold', 'country_count',
    ]
    list_filter   = ['carrier', 'is_active']
    search_fields = ['name', 'carrier', 'code']
    list_editable = ['is_active', 'cost']
    list_per_page = 50
    inlines = [ShippingBranchInline] 
 
    # ── Change form ───────────────────────────────────────────────────────────
    fieldsets = (
        ('Basic Info', {
            'fields': ('name', 'carrier', 'code', 'description', 'is_active')
        }),
        ('Pricing', {
            'fields': ('cost', 'free_shipping_threshold')
        }),
        ('Delivery Time', {
            'fields': ('estimated_days_min', 'estimated_days_max')
        }),
        ('Constraints', {
            'fields': ('max_weight', 'allowed_countries', 'excluded_products'),
            'description': (
                'allowed_countries: enter as a JSON list, e.g. ["KE","UG","TZ"]. '
                'Leave empty to allow all countries.'
            ),
        }),
    )
 
    # ── Display helpers ───────────────────────────────────────────────────────
    def estimated_delivery_text(self, obj):
        return f"{obj.estimated_days_min}–{obj.estimated_days_max} days"
    estimated_delivery_text.short_description = 'Delivery Time'
 
    def country_count(self, obj):
        count = len(obj.allowed_countries) if obj.allowed_countries else 0
        return count if count else '✓ All'
    country_count.short_description = 'Countries'


# ============================================================
#  ShippingBranch — Standalone Admin
# ============================================================
 
@admin.register(ShippingBranch)
class ShippingBranchAdmin(TransferAdminMixin, admin.ModelAdmin):
    list_display = [
        'branch', 'shipping_method', 'total_display',
        'excess_per_kg', 'phone_display', 'is_active',
    ]
    list_filter   = ['shipping_method', 'is_active']
    search_fields = ['branch', 'shipping_method__name', 'shipping_method__code']
    list_editable = ['is_active']
    list_per_page = 100
 
    def total_display(self, obj):
        return f"KES {obj.total:,.0f}"
    total_display.short_description = 'Total (0–5 kg)'
 
    def phone_display(self, obj):
        if isinstance(obj.phone, list) and obj.phone:
            return ' / '.join(obj.phone)
        return '—'
    phone_display.short_description = 'Phone'


# ============================================================
#  OrdersReport — Proxy-model admin (Reports Dashboard)
# ============================================================

@admin.register(OrdersReport)
class OrdersReportAdmin(admin.ModelAdmin):
    """
    God-level Reports Dashboard wired to reports.py analytics engine.

    This admin page is NOT a regular changelist — it is a read-only
    analytics hub that streams live data from every class in reports.py
    and exposes two PDF download endpoints:

      • /admin/orders/ordersreport/sales-pdf/   → generate_sales_pdf()
      • /admin/orders/ordersreport/branch-pdf/  → generate_branch_pdf()

    The changelist is replaced with a fully custom HTML template
    (orders/admin/report_dashboard.html) that renders KPI cards,
    tables, and download buttons directly from the context.
    """

    # ── Jazzmin sidebar icon ──────────────────────────────────────────────────
    # Set in JAZZMIN_SETTINGS["icons"] (see settings.py snippet below)
    change_list_template = "admin/orders/ordersreport/change_list.html"

    # No add / change / delete — reports are read-only
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    # ── Custom URLs ───────────────────────────────────────────────────────────
    def get_urls(self):
        from django.urls import path
        urls = super().get_urls()
        custom = [
            path(
                "dashboard/",
                self.admin_site.admin_view(self.report_dashboard_view),
                name="orders_ordersreport_dashboard",
            ),
            path(
                "sales-pdf/",
                self.admin_site.admin_view(self.sales_pdf_view),
                name="orders_ordersreport_sales_pdf",
            ),
            path(
                "branch-pdf/",
                self.admin_site.admin_view(self.branch_pdf_view),
                name="orders_ordersreport_branch_pdf",
            ),
        ]
        return custom + urls

    # ── Redirect changelist → dashboard ──────────────────────────────────────
    def changelist_view(self, request, extra_context=None):
        return self.report_dashboard_view(request)

    # ── Dashboard view ────────────────────────────────────────────────────────
    def report_dashboard_view(self, request):
        from datetime import date, timedelta
        from django.shortcuts import render
        from .reports import (
            DashboardKPIs, ProfitReport, OrderReports,
            DeliveryAnalytics, BranchAnalytics,
            PaymentFailureAnalytics, ConversionFunnel,
        )

        # ── Date range from GET params (default: last 30 days) ────────────────
        today = date.today()
        try:
            end_date   = date.fromisoformat(request.GET.get("end",   today.isoformat()))
            start_date = date.fromisoformat(request.GET.get("start", (today - timedelta(days=30)).isoformat()))
        except ValueError:
            start_date = today - timedelta(days=30)
            end_date   = today

        period_days = max((end_date - start_date).days, 1)

        # ── Gather all report data ─────────────────────────────────────────────
        kpis        = DashboardKPIs.get(period_days=period_days)
        profit      = ProfitReport.summary(start_date, end_date)
        sales_rows  = OrderReports.sales_report(start_date, end_date, "day")[-14:]  # last 14 days
        products    = OrderReports.product_performance_report(start_date, end_date)[:10]
        delivery    = DeliveryAnalytics.overview(start_date, end_date)
        carriers    = DeliveryAnalytics.by_carrier(start_date, end_date)
        branches    = BranchAnalytics.summary(start_date, end_date)[:10]
        pay_fail    = PaymentFailureAnalytics.overview(start_date, end_date)
        funnel      = ConversionFunnel.get(start_date, end_date)

        # ── Build PDF download URLs ────────────────────────────────────────────
        qs_suffix = f"?start={start_date}&end={end_date}"
        sales_pdf_url  = reverse("admin:orders_ordersreport_sales_pdf")  + qs_suffix
        branch_pdf_url = reverse("admin:orders_ordersreport_branch_pdf") + qs_suffix

        context = {
            **self.admin_site.each_context(request),
            "title":          "Orders Reports Dashboard",
            "opts":           OrdersReport._meta,
            "start_date":     start_date,
            "end_date":       end_date,
            "kpis":           kpis,
            "profit":         profit,
            "sales_rows":     sales_rows,
            "products":       products,
            "delivery":       delivery,
            "carriers":       carriers,
            "branches":       branches,
            "pay_fail":       pay_fail,
            "funnel":         funnel,
            "sales_pdf_url":  sales_pdf_url,
            "branch_pdf_url": branch_pdf_url,
        }

        return render(request, "admin/orders/ordersreport/change_list.html", context)

    # ── Sales PDF view ────────────────────────────────────────────────────────
    def sales_pdf_view(self, request):
        from datetime import date, timedelta
        from .reports import generate_sales_pdf

        today = date.today()
        try:
            end_date   = date.fromisoformat(request.GET.get("end",   today.isoformat()))
            start_date = date.fromisoformat(request.GET.get("start", (today - timedelta(days=30)).isoformat()))
        except ValueError:
            start_date = today - timedelta(days=30)
            end_date   = today

        buf = generate_sales_pdf(start_date, end_date)
        filename = f"sales_report_{start_date}_{end_date}.pdf"
        response = HttpResponse(buf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    # ── Branch PDF view ───────────────────────────────────────────────────────
    def branch_pdf_view(self, request):
        from datetime import date, timedelta
        from .reports import generate_branch_pdf

        today = date.today()
        try:
            end_date   = date.fromisoformat(request.GET.get("end",   today.isoformat()))
            start_date = date.fromisoformat(request.GET.get("start", (today - timedelta(days=30)).isoformat()))
        except ValueError:
            start_date = today - timedelta(days=30)
            end_date   = today

        buf = generate_branch_pdf(start_date, end_date)
        filename = f"branch_report_{start_date}_{end_date}.pdf"
        response = HttpResponse(buf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response