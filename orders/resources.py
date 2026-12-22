import json

from import_export import resources, fields, widgets

from products.transfer_registry import TransferConfig, register
from .models import Order, OrderItem, ShippingMethod, ShippingBranch


class OrderResource(resources.ModelResource):
    customer_email = fields.Field(column_name='customer_email', attribute='customer__user__email')
    customer_name = fields.Field(column_name='customer_name')

    class Meta:
        model = Order
        fields = (
            'order_number', 'customer_email', 'customer_name', 'status',
            'payment_status', 'subtotal', 'tax_amount', 'shipping_cost',
            'discount_amount', 'total', 'created_at', 'tracking_number'
        )
        export_order = fields

    def dehydrate_customer_name(self, order):
        if order.customer and order.customer.user:
            return order.customer.user.get_full_name()
        return f'{order.guest_first_name} {order.guest_last_name}'.strip()


class OrderItemResource(resources.ModelResource):
    product_name = fields.Field(column_name='product_name', attribute='product__name')
    product_sku = fields.Field(column_name='product_sku', attribute='product__sku')
    order_number = fields.Field(column_name='order_number', attribute='order__order_number')

    class Meta:
        model = OrderItem
        fields = ('order_number', 'product_name', 'product_sku', 'quantity', 'price', 'discount', 'total')
        export_order = fields


class ShippingMethodResource(resources.ModelResource):
    """
    Handles bulk import/export of ShippingMethod records.

    Columns:
        name, carrier, code, description, cost,
        free_shipping_threshold, is_active,
        estimated_days_min, estimated_days_max,
        max_weight, allowed_countries

    - `code` is the natural key: existing rows are updated, new rows created.
    - `allowed_countries`: comma-separated ISO codes (KE,UG,TZ) or blank for all.
      Blank cells are stored as [] — never NULL.
    - `excluded_products` is intentionally skipped on import (M2M — manage
      those manually in the change form).
    - Boolean `is_active`: accepts 1/0, true/false, yes/no (case-insensitive).
    """

    # CharWidget so the raw cell value reaches before_import_row unchanged.
    allowed_countries = fields.Field(
        column_name='allowed_countries',
        attribute='allowed_countries',
        widget=widgets.CharWidget(),
    )

    class Meta:
        model = ShippingMethod
        import_id_fields = ('code',)
        fields = (
            'name', 'carrier', 'code', 'description',
            'cost', 'free_shipping_threshold', 'is_active',
            'estimated_days_min', 'estimated_days_max',
            'max_weight', 'allowed_countries',
        )
        export_order = fields
        skip_unchanged = True
        report_skipped = True

    def dehydrate_allowed_countries(self, obj):
        if isinstance(obj.allowed_countries, list):
            return ','.join(obj.allowed_countries)
        return ''

    # Blank cells → []   |   "KE,UG" → ["KE","UG"]   |   '["KE"]' or a JSON list → ["KE"]
    def before_import_row(self, row, **kwargs):
        if 'allowed_countries' not in row:
            return
        raw = row['allowed_countries'] or ''
        if isinstance(raw, list):
            return
        raw = str(raw).strip()
        if raw.startswith('['):
            row['allowed_countries'] = json.loads(raw)  # invalid JSON is reported as a row error
        else:
            row['allowed_countries'] = [c.strip().upper() for c in raw.split(',') if c.strip()]

    # Assign the converted list directly so CharWidget doesn't stringify it again.
    def import_field(self, field, instance, row, is_m2m=False, **kwargs):
        if field.attribute == 'allowed_countries':
            if 'allowed_countries' in row:
                instance.allowed_countries = row['allowed_countries']
            return
        super().import_field(field, instance, row, is_m2m, **kwargs)


class ShippingBranchResource(resources.ModelResource):
    """
    Bulk import/export of ShippingBranch records.

    Columns:
        shipping_method_code, branch,
        rate, fuel_surcharge, vat, total, excess_per_kg,
        phone, email, is_active

    - `shipping_method_code` + `branch` together are the natural key.
      The shipping method must already exist (matched by code).
    - `phone`: comma-separated numbers, e.g.  0722 200561,0733 433800
      Stored as a JSON list. Omit the column to leave numbers unchanged.
    - `is_active`: 1/0, true/false, yes/no (case-insensitive).
    """

    shipping_method_code = fields.Field(
        column_name='shipping_method_code',
        attribute='shipping_method',
        widget=widgets.ForeignKeyWidget(ShippingMethod, field='code'),
    )
    phone = fields.Field(column_name='phone', attribute='phone', widget=widgets.CharWidget())

    class Meta:
        model = ShippingBranch
        import_id_fields = ('shipping_method_code', 'branch')
        fields = (
            'shipping_method_code', 'branch',
            'rate', 'fuel_surcharge', 'vat', 'total', 'excess_per_kg',
            'phone', 'email', 'is_active',
        )
        export_order = fields
        skip_unchanged = True
        report_skipped = True

    def dehydrate_phone(self, obj):
        if isinstance(obj.phone, list):
            return ','.join(obj.phone)
        return ''

    def before_import_row(self, row, **kwargs):
        if 'phone' not in row or isinstance(row['phone'], list):
            return
        raw = str(row['phone'] or '').strip()
        row['phone'] = [p.strip() for p in raw.split(',') if p.strip()]

    def import_field(self, field, instance, row, is_m2m=False, **kwargs):
        if field.attribute == 'phone':
            if 'phone' in row:
                instance.phone = row['phone']
            return
        super().import_field(field, instance, row, is_m2m, **kwargs)


# ─────────────────────────────────────────────────────────────────────────────
# Background import / export definitions
# ─────────────────────────────────────────────────────────────────────────────

register(TransferConfig(
    key='orders.order', resource_class=OrderResource, noun='orders', can_import=False,
    select_related=('customer__user',), notification_type='order',
))

register(TransferConfig(
    key='orders.orderitem', resource_class=OrderItemResource, noun='order items', can_import=False,
    select_related=('order', 'product'), notification_type='order',
))

register(TransferConfig(
    key='orders.shippingmethod', resource_class=ShippingMethodResource, noun='shipping methods',
    required_columns=(('code',),), match_on='code', notification_type='order',
    import_hint='allowed_countries is comma-separated (KE,UG,TZ); leave blank to allow all.',
    example={'name': 'Standard Courier', 'carrier': 'Acme', 'code': 'ACME-STD', 'cost': '350.00',
             'is_active': '1', 'estimated_days_min': '1', 'estimated_days_max': '3',
             'allowed_countries': 'KE,UG'},
))

register(TransferConfig(
    key='orders.shippingbranch', resource_class=ShippingBranchResource, noun='shipping branches',
    required_columns=(('shipping_method_code',), ('branch',)), match_on='shipping_method_code + branch',
    notification_type='order', select_related=('shipping_method',),
    import_hint='The shipping method must already exist. phone numbers are comma-separated.',
    example={'shipping_method_code': 'ACME-STD', 'branch': 'Nakuru', 'rate': '300', 'fuel_surcharge': '0',
             'vat': '48', 'total': '348', 'excess_per_kg': '50', 'phone': '0700 000000', 'is_active': '1'},
))
