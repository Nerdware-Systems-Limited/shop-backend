import json
import requests
from django.core.files.base import ContentFile
from django.utils.text import slugify
from import_export import resources, fields, widgets
from import_export.widgets import ForeignKeyWidget

from .models import Category, Brand, Product, ProductImage
from .transfer_registry import TransferConfig, register


# ─────────────────────────────────────────────────────────────────────────────
# CATEGORY RESOURCE
# ─────────────────────────────────────────────────────────────────────────────

class BlankTextMixin:
    """Excel/CSV exports write empty text cells as None; the DB columns are NOT NULL (blank='')."""
    text_columns = (
        'description', 'short_description', 'manufacturer', 'model_number',
        'warranty_details', 'badge_text', 'meta_title', 'meta_description',
        'seo_keywords', 'canonical_url', 'icon', 'website', 'category', 'brand',
        'sku', 'slug', 'name',
    )

    def before_import_row(self, row, row_number=None, **kwargs):
        for col in self.text_columns:
            if col in row and row[col] is None:
                row[col] = ''
        super().before_import_row(row, row_number=row_number, **kwargs)


class IgnoreIdMixin:
    """
    Never write the sheet's ``id``: ids differ between databases, so importing one could overwrite an
    unrelated record. Rows are matched by import_id_fields (sku / slug) only.
    """

    def import_field(self, field, instance, row, is_m2m=False, **kwargs):
        if field.attribute == 'id':
            return
        super().import_field(field, instance, row, is_m2m, **kwargs)


class SlugFromNameMixin:
    """Rows are matched by slug; let a sheet leave the column out and derive it from the name."""

    def before_import(self, dataset, **kwargs):
        if 'slug' not in (dataset.headers or []) and 'name' in dataset.headers:
            name_at = dataset.headers.index('name')
            dataset.append_col([slugify(row[name_at] or '') for row in dataset], header='slug')
        super().before_import(dataset, **kwargs)


class CategoryResource(SlugFromNameMixin, IgnoreIdMixin, BlankTextMixin, resources.ModelResource):
    parent = fields.Field(
        column_name='parent',
        attribute='parent',
        widget=ForeignKeyWidget(Category, field='name')
    )

    class Meta:
        model = Category
        import_id_fields = ('slug',)
        fields = (
            'id', 'name', 'slug', 'description', 'parent',
            'is_active', 'display_order', 'icon',
            'meta_title', 'meta_description', 'seo_keywords',
        )
        skip_unchanged = True
        report_skipped = True

    def before_import_row(self, row, row_number=None, **kwargs):
        super().before_import_row(row, row_number=row_number, **kwargs)
        if not row.get('slug') and row.get('name'):
            row['slug'] = slugify(row['name'])


# ─────────────────────────────────────────────────────────────────────────────
# BRAND RESOURCE
# ─────────────────────────────────────────────────────────────────────────────

class BrandResource(SlugFromNameMixin, IgnoreIdMixin, BlankTextMixin, resources.ModelResource):
    class Meta:
        model = Brand
        import_id_fields = ('slug',)
        fields = (
            'id', 'name', 'slug', 'description', 'website',
            'is_active', 'is_featured', 'display_order',
            'meta_title', 'meta_description',
        )
        skip_unchanged = True
        report_skipped = True

    def before_import_row(self, row, row_number=None, **kwargs):
        super().before_import_row(row, row_number=row_number, **kwargs)
        if not row.get('slug') and row.get('name'):
            row['slug'] = slugify(row['name'])


# ─────────────────────────────────────────────────────────────────────────────
# CUSTOM WIDGETS
# ─────────────────────────────────────────────────────────────────────────────

class SpecificationsWidget(widgets.Widget):
    def clean(self, value, row=None, **kwargs):
        if not value:
            return {}
        if isinstance(value, dict):
            return value
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {}

    def render(self, value, obj=None, **kwargs):
        if not value:
            return ''
        return json.dumps(value)


class DimensionsWidget(widgets.Widget):
    def clean(self, value, row=None, **kwargs):
        if not value:
            return {}
        if isinstance(value, dict):
            return value
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            parts = str(value).replace(' ', '').split('x')
            if len(parts) == 3:
                try:
                    return {'length': float(parts[0]), 'width': float(parts[1]), 'height': float(parts[2])}
                except ValueError:
                    pass
            return {}

    def render(self, value, obj=None, **kwargs):
        if not value:
            return ''
        return json.dumps(value)


class ImageURLWidget(widgets.Widget):
    def clean(self, value, row=None, **kwargs):
        return value or ''

    def render(self, value, obj=None, **kwargs):
        return value.url if value else ''


# ─────────────────────────────────────────────────────────────────────────────
# PRODUCT RESOURCE
# ─────────────────────────────────────────────────────────────────────────────

class ProductResource(IgnoreIdMixin, BlankTextMixin, resources.ModelResource):
    category = fields.Field(
        column_name='category',
        attribute='category',
        widget=ForeignKeyWidget(Category, field='name')
    )
    brand = fields.Field(
        column_name='brand',
        attribute='brand',
        widget=ForeignKeyWidget(Brand, field='name')
    )
    specifications = fields.Field(
        column_name='specifications',
        attribute='specifications',
        widget=SpecificationsWidget()
    )
    dimensions = fields.Field(
        column_name='dimensions',
        attribute='dimensions',
        widget=DimensionsWidget()
    )
    og_image_url = fields.Field(
        column_name='og_image_url',
        attribute='og_image',
        widget=ImageURLWidget()
    )
    image_urls = fields.Field(
        column_name='image_urls',
        attribute=None,
    )

    class Meta:
        model = Product
        import_id_fields = ('sku',)
        skip_unchanged = True
        report_skipped = True
        fields = (
            'id', 'name', 'slug', 'sku',
            'description', 'short_description',
            'category', 'brand', 'manufacturer', 'model_number',
            'price', 'cost_price', 'discount_percentage',
            'sale_price', 'sale_starts_at', 'sale_ends_at',
            'is_new_arrival', 'new_arrival_until', 'is_bestseller',
            'is_on_sale', 'badge_text', 'badge_color',
            'specifications', 'weight', 'dimensions', 'condition',
            'warranty_period', 'warranty_details',
            'stock_quantity', 'low_stock_threshold',
            'preorder_available', 'preorder_release_date',
            'backorder_allowed', 'restock_date',
            'requires_shipping', 'is_fragile', 'shipping_class',
            'max_quantity_per_order',
            'display_order', 'popularity_score',
            'has_variants',
            'is_active', 'is_featured', 'visibility', 'publish_date',
            'meta_title', 'meta_description', 'seo_keywords',
            'canonical_url', 'og_image_url',
            'image_urls',
        )

    def before_import_row(self, row, row_number=None, **kwargs):
        super().before_import_row(row, row_number=row_number, **kwargs)
        # New products only: an existing product keeps its slug (and therefore its URL).
        if (not row.get('slug') and row.get('name') and row.get('sku')
                and not Product.objects.filter(sku=row['sku']).exists()):
            row['slug'] = slugify(f"{row['name']}-{row['sku']}")

        category_name = str(row.get('category') or '').strip()
        if category_name:
            Category.objects.get_or_create(
                name=category_name,
                defaults={
                    'slug': slugify(category_name),
                    'is_active': True,
                }
            )

        brand_name = str(row.get('brand') or '').strip()
        if brand_name:
            Brand.objects.get_or_create(
                name=brand_name,
                defaults={
                    'slug': slugify(brand_name),
                    'is_active': True,
                }
            )

    skip_images = False  # set by the background job for dry runs / "don't download images"

    def after_save_instance(self, instance, row, **kwargs):
        if self.skip_images or kwargs.get('dry_run'):
            return
        og_url = (row.get('og_image_url') or '').strip()
        if og_url and not instance.og_image:
            self._attach_image(instance, og_url, field='og_image')

        raw_image_urls = row.get('image_urls', '')
        # Re-importing a sheet must not duplicate gallery images that are already attached.
        if raw_image_urls and not instance.images.exists():
            urls = [u.strip() for u in str(raw_image_urls).split('|') if u.strip()]
            for idx, url in enumerate(urls):
                self._create_product_image(instance, url, order=idx, is_primary=(idx == 0))

    def dehydrate_image_urls(self, product):
        return '|'.join(
            img.image.url
            for img in product.images.all().order_by('order')
            if img.image
        )

    @staticmethod
    def _attach_image(instance, url, field='og_image'):
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            filename = url.split('/')[-1].split('?')[0] or 'og_image.jpg'
            getattr(instance, field).save(filename, ContentFile(response.content), save=True)
        except Exception:
            pass

    @staticmethod
    def _create_product_image(product, url, order=0, is_primary=False):
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            filename = url.split('/')[-1].split('?')[0] or f'product_{order}.jpg'
            img = ProductImage(product=product, order=order, is_primary=is_primary)
            img.image.save(filename, ContentFile(response.content), save=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Background import / export definitions
# ─────────────────────────────────────────────────────────────────────────────

# Columns grouped for the export picker. Anything not listed lands in "Other".
PRODUCT_FIELD_GROUPS = [
    ('Identity', ['id', 'sku', 'name', 'slug', 'category', 'brand', 'manufacturer', 'model_number']),
    ('Pricing & sales', ['price', 'cost_price', 'discount_percentage', 'sale_price', 'sale_starts_at',
                         'sale_ends_at', 'is_on_sale']),
    ('Stock', ['stock_quantity', 'low_stock_threshold', 'preorder_available', 'preorder_release_date',
               'backorder_allowed', 'restock_date']),
    ('Content', ['description', 'short_description', 'specifications', 'weight', 'dimensions', 'condition',
                 'warranty_period', 'warranty_details', 'image_urls', 'og_image_url']),
    ('Merchandising', ['is_active', 'is_featured', 'is_new_arrival', 'new_arrival_until', 'is_bestseller',
                       'badge_text', 'badge_color', 'visibility', 'publish_date', 'display_order',
                       'popularity_score', 'has_variants']),
    ('Shipping', ['requires_shipping', 'is_fragile', 'shipping_class', 'max_quantity_per_order']),
    ('SEO', ['meta_title', 'meta_description', 'seo_keywords', 'canonical_url']),
]

register(TransferConfig(
    key='products.product', resource_class=ProductResource, noun='products',
    required_columns=(('sku',),), match_on='sku', has_images=True,
    import_hint='image_urls are separated by |; specifications is JSON; unknown categories and brands '
                'are created automatically.',
    field_groups=PRODUCT_FIELD_GROUPS,
    select_related=('category', 'brand'), prefetch_related=('images',),
    example={'sku': 'EXAMPLE-001', 'name': 'Example Speaker', 'category': 'Speakers', 'brand': 'Acme',
             'price': '4999.00', 'stock_quantity': '10', 'is_active': '1',
             'specifications': '{"Power": "100W"}',
             'image_urls': 'https://example.com/a.jpg|https://example.com/b.jpg'},
))

register(TransferConfig(
    key='products.category', resource_class=CategoryResource, noun='categories',
    required_columns=(('slug', 'name'),), match_on='slug', select_related=('parent',),
    import_hint='A blank slug is generated from the name. A parent (by name) must already exist or '
                'appear earlier in the sheet.',
    example={'name': 'Subwoofers', 'slug': 'subwoofers', 'is_active': '1', 'display_order': '10'},
))

register(TransferConfig(
    key='products.brand', resource_class=BrandResource, noun='brands',
    required_columns=(('slug', 'name'),), match_on='slug',
    import_hint='A blank slug is generated from the name.',
    example={'name': 'Acme', 'slug': 'acme', 'website': 'https://example.com', 'is_active': '1'},
))
