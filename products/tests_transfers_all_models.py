import csv
import io
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse

from customers.models import Address

from orders.models import Order, ShippingBranch, ShippingMethod
from .models import Brand, Category, Product, ProductTransferJob
from .transfers import execute_job

MODELS = ['products_product', 'products_category', 'products_brand', 'orders_order',
          'orders_orderitem', 'orders_shippingmethod', 'orders_shippingbranch']
EXPORT_ONLY = ['orders_order', 'orders_orderitem']
PLAIN_STATIC = 'django.contrib.staticfiles.storage.StaticFilesStorage'


@override_settings(STATICFILES_STORAGE=PLAIN_STATIC, STATIC_URL='/static/',
                   CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class AllModelTransferTests(TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        override = override_settings(PRODUCT_TRANSFER_DIR=tmp)
        override.enable()
        self.addCleanup(override.disable)
        # FileField storage is bound at class load, so point it at the temp dir too.
        for name in ('source_file', 'result_file'):
            storage = ProductTransferJob._meta.get_field(name).storage
            old = storage.__dict__.copy()
            storage.__dict__.clear()
            storage.__init__(location=tmp)
            self.addCleanup(lambda s=storage, d=old: (s.__dict__.clear(), s.__dict__.update(d)))
        self.client.force_login(User.objects.create_superuser('boss', 'boss@example.com', 'pw'))

    def url(self, model, name, *args):
        return reverse(f'admin:{model}_{name}', args=args)

    def export(self, model, **data):
        with self.captureOnCommitCallbacks(execute=False):
            response = self.client.post(self.url(model, 'transfer_export'),
                                        {'file_format': 'csv', 'scope': 'all', **data})
        self.assertEqual(response.status_code, 302)
        job = execute_job(ProductTransferJob.objects.latest('pk').pk)
        self.assertEqual(job.status, job.STATUS_SUCCESS, job.message)
        with job.result_file.open('rb') as fh:
            return job, list(csv.DictReader(io.StringIO(fh.read().decode('utf-8-sig'))))

    def run_import(self, model, text, dry_run=False):
        job = ProductTransferJob.objects.create(
            kind='import', file_format='csv', dry_run=dry_run,
            options={'model': model.replace('_', '.', 1), 'on_error': 'skip'})
        job.source_file.save('in.csv', ContentFile(text.encode()), save=True)
        return execute_job(job.pk)

    def test_every_screen_renders(self):
        for model in MODELS:
            with self.subTest(model):
                changelist = self.client.get(self.url(model, 'changelist'))
                self.assertContains(changelist, self.url(model, 'transfer_export'))
                request = changelist.wsgi_request
                self.assertIn('export_selected_in_background',
                              changelist.context['cl'].model_admin.get_actions(request))
                for name in ('transfers', 'transfer_export'):
                    self.assertEqual(self.client.get(self.url(model, name)).status_code, 200)
                imports = self.client.get(self.url(model, 'transfer_import'))
                self.assertEqual(imports.status_code, 403 if model in EXPORT_ONLY else 200)
                if model not in EXPORT_ONLY:
                    for fmt in ('csv', 'xlsx', 'json'):
                        template = self.client.get(self.url(model, 'transfer_template', fmt))
                        self.assertEqual(template.status_code, 200)
                job, _ = self.export(model)
                for name in ('transfer_job', 'transfer_status'):
                    self.assertEqual(self.client.get(self.url(model, name, job.pk)).status_code, 200)
                self.assertContains(self.client.get(self.url(model, 'transfers')),
                                    self.url(model, 'transfer_job', job.pk))

    def test_jobs_are_not_reachable_through_another_model(self):
        job, _ = self.export('orders_order')
        for model in ('products_brand', 'products_product'):
            self.assertEqual(self.client.get(self.url(model, 'transfer_job', job.pk)).status_code, 404)
            self.assertEqual(
                self.client.get(self.url(model, 'transfer_download', job.pk, 'result')).status_code, 404)

    def test_order_export_includes_guest_name_and_respects_selection(self):
        customer = User.objects.create_user('buyer', 'buyer@example.com').customer
        address = Address.objects.create(customer=customer, street_address='1 Road', city='Nairobi')
        common = dict(billing_address=address, shipping_address=address, subtotal=10, total=10)
        wanted = Order.objects.create(is_guest=True, guest_first_name='Gina', guest_last_name='Guest', **common)
        Order.objects.create(customer=customer, **common)
        response = self.client.post(self.url('orders_order', 'changelist'),
                                    {'action': 'export_selected_in_background', '_selected_action': [wanted.pk]})
        self.assertIn(f'ids={wanted.pk}', response['Location'])
        with self.captureOnCommitCallbacks(execute=False):
            self.client.post(response['Location'], {'file_format': 'csv', 'scope': 'selected'})
        job = execute_job(ProductTransferJob.objects.latest('pk').pk)
        with job.result_file.open('rb') as fh:
            rows = list(csv.DictReader(io.StringIO(fh.read().decode('utf-8-sig'))))
        self.assertEqual([r['customer_name'] for r in rows], ['Gina Guest'])

    def test_category_and_brand_import(self):
        for model, cls in (('products_category', Category), ('products_brand', Brand)):
            with self.subTest(model):
                sheet = 'name,description\nAlpha,\nBeta,second\n'
                job = self.run_import(model, sheet, dry_run=True)
                self.assertEqual((job.status, job.error_count), ('success', 0), job.errors)
                self.assertEqual(cls.objects.count(), 0)
                job = self.run_import(model, sheet)
                self.assertEqual((job.error_count, cls.objects.count()), (0, 2), job.errors)
                job = self.run_import(model, sheet)
                self.assertEqual((job.totals['skip'], cls.objects.count()), (2, 2), job.errors)

    def test_shipping_import_and_omitted_columns_are_kept(self):
        job = self.run_import('orders_shippingmethod',
                              'code,name,carrier,cost,estimated_days_min,estimated_days_max,allowed_countries\n'
                              'STD,Standard,Acme,300,1,3,"ke,ug"\n')
        self.assertEqual(job.error_count, 0, job.errors)
        self.assertEqual(ShippingMethod.objects.get().allowed_countries, ['KE', 'UG'])
        head = 'shipping_method_code,branch,rate,fuel_surcharge,vat,total,excess_per_kg'
        job = self.run_import('orders_shippingbranch', f'{head},phone\nSTD,Nakuru,1,0,0,1,0,0700\n')
        self.assertEqual(job.error_count, 0, job.errors)
        job = self.run_import('orders_shippingbranch', f'{head}\nSTD,Nakuru,2,0,0,2,0\n')
        self.assertEqual(job.error_count, 0, job.errors)
        self.assertEqual(ShippingBranch.objects.get().phone, ['0700'])

    def test_import_rejects_missing_key_column_and_export_only_models(self):
        self.assertIn("'slug' or 'name'", self.run_import('products_brand', 'website\nx\n').message)
        self.assertIn('not supported', self.run_import('orders_order', 'total\n1\n').message)

    def test_sheet_from_another_database_cannot_overwrite_or_reslug(self):
        category = Category.objects.create(name='Audio')
        brand = Brand.objects.create(name='Acme')
        common = dict(category=category, brand=brand, description='d', price=10)
        mine = Product.objects.create(sku='A1', name='Mine', slug='keep-me', **common)
        other = Product.objects.create(sku='B2', name='Other', slug='other', **common)
        sheet = ('id,sku,name,category,brand,description,price\n'
                 f'{other.pk},A1,Renamed,Audio,Acme,d,20\n'
                 f'{other.pk},C3,Brand new,Audio,Acme,d,30\n')
        job = self.run_import('products_product', sheet)
        self.assertEqual(job.error_count, 0, job.errors)
        mine.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((mine.name, mine.slug), ('Renamed', 'keep-me'))
        self.assertEqual((other.sku, other.name), ('B2', 'Other'))
        self.assertEqual(Product.objects.count(), 3)
