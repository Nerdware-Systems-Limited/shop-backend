"""Google Merchant Center product feed, built live from the database."""
import html
import re
import xml.etree.ElementTree as ET
from decimal import Decimal

from django.conf import settings
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import strip_tags
from django.views.decorators.http import require_GET

from .models import Product

G_NS = 'http://base.google.com/ns/1.0'
ET.register_namespace('g', G_NS)

# Catch-all brand records: never send these to Google as a brand name
PLACEHOLDER_BRANDS = {'generic', 'other', 'others'}
# Characters XML 1.0 does not allow; one of them would make the whole feed unreadable
XML_ILLEGAL = re.compile('[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


def _clean(value, limit=None):
    text = XML_ILLEGAL.sub('', str(value or '')).strip()
    return text[:limit] if limit else text


def _plain_text(markup):
    # Keep a space where a block ends, so headings do not run into the next sentence
    spaced = re.sub(r'(?i)(<br\s*/?>|</(?:p|div|li|ul|ol|tr|h[1-6])>)', r'\1 ', markup or '')
    return ' '.join(html.unescape(strip_tags(spaced)).split())


def _money(amount):
    return f'{Decimal(amount).quantize(Decimal("0.01"))} KES'


def _availability(product):
    """Returns (availability, date). Google requires a date for preorder and backorder."""
    if product.stock_quantity > 0:
        return 'in_stock', None
    if product.preorder_available and product.preorder_release_date:
        return 'preorder', product.preorder_release_date
    if product.backorder_allowed and product.restock_date:
        return 'backorder', product.restock_date
    return 'out_of_stock', None


def _feed_products():
    return (
        Product.objects
        .filter(is_active=True, visibility='public', price__gt=0)
        .filter(Q(publish_date__isnull=True) | Q(publish_date__lte=timezone.now()))
        .select_related('brand', 'category')
        .prefetch_related('images')
        .order_by('pk')
    )


def _add_item(channel, request, product):
    images = sorted(product.images.all(), key=lambda i: (not i.is_primary, i.order, i.pk))
    urls = [request.build_absolute_uri(i.image.url) for i in images if i.image]
    current = product.current_price
    # Google rejects items without an image or a price
    if not urls or current <= 0:
        return

    item = ET.SubElement(channel, 'item')

    def add(tag, value):
        ET.SubElement(item, f'{{{G_NS}}}{tag}').text = value

    add('id', _clean(product.sku, 50))
    add('title', _clean(product.name, 150))
    description = _plain_text(product.description or product.short_description)
    add('description', _clean(description or product.name, 5000))
    add('link', f'{settings.FEED_SITE_URL}/product/{product.slug}')
    add('image_link', urls[0])
    for url in urls[1:11]:
        add('additional_image_link', url)

    add('price', _money(max(product.price, current)))
    if current < product.price:
        add('sale_price', _money(current))

    availability, date = _availability(product)
    add('availability', availability)
    if date:
        add('availability_date', f'{date.isoformat()}T00:00+0300')

    add('condition', product.condition)
    add('product_type', _clean(product.category.name, 750))

    brand = _clean(product.brand.name, 70)
    mpn = _clean(product.model_number, 70)
    if brand.lower() in PLACEHOLDER_BRANDS:
        brand = ''
    if brand:
        add('brand', brand)
    if mpn:
        add('mpn', mpn)
    # Only declare "no identifiers exist" for unbranded goods. An item filed under
    # "Others" may well have a real brand, so nothing is claimed about it.
    if product.brand.name.strip().lower() == 'generic' and not mpn:
        add('identifier_exists', 'no')


@require_GET
def google_product_feed(request):
    rss = ET.Element('rss', version='2.0')
    channel = ET.SubElement(rss, 'channel')
    ET.SubElement(channel, 'title').text = 'SoundWave Audio'
    ET.SubElement(channel, 'link').text = settings.FEED_SITE_URL
    ET.SubElement(channel, 'description').text = 'SoundWave Audio product feed'
    for product in _feed_products():
        _add_item(channel, request, product)

    body = ET.tostring(rss, encoding='utf-8', xml_declaration=True)
    return HttpResponse(body, content_type='application/xml; charset=utf-8')
