import xml.etree.ElementTree as ET
from decimal import Decimal

from django.test import TestCase, override_settings

from .models import Brand, Category, Product, ProductImage

G = '{http://base.google.com/ns/1.0}'


@override_settings(FEED_SITE_URL='https://shop.example')
class GoogleProductFeedTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name='Amplifiers')

    def make(self, sku, brand='Pioneer', image=True, **extra):
        fields = dict(name=f'Item {sku}', sku=sku, description='<h3>Features</h3><p>Loud &amp; clear\x0b</p>',
                      category=self.category, price=Decimal('1000'), stock_quantity=5,
                      brand=Brand.objects.get_or_create(name=brand)[0])
        fields.update(extra)
        product = Product.objects.create(**fields)
        if image:
            ProductImage.objects.create(product=product, image=f'products/{sku}.png', is_primary=True)
        return product

    def items(self):
        response = self.client.get('/google-feed.xml')
        self.assertEqual(response.status_code, 200)
        self.assertIn('application/xml', response['Content-Type'])
        root = ET.fromstring(response.content)
        return {i.findtext(f'{G}id'): i for i in root.iter('item')}

    def test_item_fields_and_sale_price(self):
        product = self.make('A1', sale_price=Decimal('800'), model_number='GM-1')
        item = self.items()['A1']
        self.assertEqual(item.findtext(f'{G}link'), f'https://shop.example/product/{product.slug}')
        self.assertEqual(item.findtext(f'{G}description'), 'Features Loud & clear')
        self.assertIn('products/A1.png', item.findtext(f'{G}image_link'))
        self.assertEqual(item.findtext(f'{G}price'), '1000.00 KES')
        self.assertEqual(item.findtext(f'{G}sale_price'), '800.00 KES')
        self.assertEqual(item.findtext(f'{G}availability'), 'in_stock')
        self.assertEqual(item.findtext(f'{G}brand'), 'Pioneer')
        self.assertEqual(item.findtext(f'{G}mpn'), 'GM-1')

    def test_placeholder_brands_are_omitted(self):
        self.make('G1', brand='Generic')
        self.make('O1', brand='Others')
        items = self.items()
        self.assertIsNone(items['G1'].find(f'{G}brand'))
        self.assertEqual(items['G1'].findtext(f'{G}identifier_exists'), 'no')
        self.assertIsNone(items['O1'].find(f'{G}brand'))
        self.assertIsNone(items['O1'].find(f'{G}identifier_exists'))

    def test_unsellable_products_are_excluded(self):
        self.make('HIDDEN', visibility='hidden')
        self.make('INACTIVE', is_active=False)
        self.make('NOIMAGE', image=False)
        self.make('FREE', price=Decimal('0'))
        self.make('OUT', stock_quantity=0)
        items = self.items()
        self.assertEqual(list(items), ['OUT'])
        self.assertEqual(items['OUT'].findtext(f'{G}availability'), 'out_of_stock')
