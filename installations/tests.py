from datetime import date
from decimal import Decimal

import tablib
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from products.models import ProductTransferJob
from products.transfers import execute_job
from .models import InstallationJob, InstalledItem
from .resources import InstallationJobResource, parse_car, parse_items
from django.db import connection
from django.test.utils import CaptureQueriesContext
from .models import InstallationImage, InstallationJob


class ParsingTests(APITestCase):
    def test_items(self):
        got = parse_items('9" Radio @ 25,000; 2 x Speakers = KSh 4500/-\n6x9 Speakers | Pioneer GM-A6704')
        self.assertEqual([(i['quantity'], i['name'], i['unit_price']) for i in got], [
            (1, '9" Radio', Decimal('25000.00')), (2, 'Speakers', Decimal('4500.00')),
            (1, '6x9 Speakers', None), (1, 'Pioneer GM-A6704', None)])
        with self.assertRaises(ValueError):
            parse_items('Radio @ call me')

    def test_car(self):
        self.assertEqual(parse_car('Toyota Prado J150 2018'), ('Toyota', 'Prado J150', 2018))
        self.assertEqual(parse_car('Range Rover Sport'), ('Land Rover', 'Range Rover Sport', None))
        self.assertEqual(parse_car('Fielder'), ('', 'Fielder', None))


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class ImportTests(APITestCase):
    def run_sheet(self, headers, *rows, dry_run=False):
        job = ProductTransferJob.objects.create(
            kind='import', file_format='xlsx', dry_run=dry_run,
            options={'model': 'installations.installationjob', 'on_error': 'skip'})
        data = tablib.Dataset(*rows, headers=headers).export('xlsx')
        job.source_file.save('jobs.xlsx', ContentFile(data), save=True)
        self.addCleanup(job.source_file.delete, save=False)
        job = execute_job(job.pk)
        if job.result_file:
            self.addCleanup(job.result_file.delete, save=False)
        return job

    HEADERS = ['Car Name', 'Date', 'Installed Items', 'Price']
    ROW = ('Toyota Prado 2018', '01/12/2026', 'Android Radio @ 25000; 2 x Door Speakers', '40,000')

    def test_import_creates_hidden_job_with_items(self):
        dry = self.run_sheet(self.HEADERS, self.ROW, dry_run=True)
        self.assertEqual((dry.error_count, InstallationJob.objects.count()), (0, 0), dry.errors)
        job = self.run_sheet(self.HEADERS, self.ROW)
        self.assertEqual(job.error_count, 0, job.errors)
        saved = InstallationJob.objects.get()
        self.assertEqual((saved.vehicle_make.name, saved.vehicle_model, saved.vehicle_year),
                         ('Toyota', 'Prado', 2018))
        self.assertEqual((saved.job_date, saved.total_cost, saved.is_public),
                         (date(2026, 12, 1), Decimal('40000'), False))
        self.assertEqual([(i.name, i.quantity, i.category) for i in saved.installed_items.all()],
                         [('Android Radio', 1, 'head_unit'), ('Door Speakers', 2, 'speakers')])

    def test_reimport_is_unchanged_and_a_later_price_updates(self):
        self.run_sheet(self.HEADERS, self.ROW[:3] + ('',))
        self.assertEqual(InstallationJob.objects.get().total_cost, Decimal('25000'))
        again = self.run_sheet(self.HEADERS, self.ROW[:3] + ('',))
        self.assertEqual(again.totals['skip'], 1, again.errors)
        priced = self.run_sheet(self.HEADERS, self.ROW[:3] + ('20000',))
        self.assertEqual((priced.totals['update'], InstallationJob.objects.count()), (1, 1), priced.errors)
        self.assertEqual(InstallationJob.objects.get().total_cost, Decimal('20000'))
        self.assertEqual(InstalledItem.objects.count(), 2)

    def test_export_reimports_without_changes_and_keeps_seo(self):
        self.run_sheet(self.HEADERS, self.ROW)
        InstallationJob.objects.update(meta_title='My SEO', is_public=True)
        data = InstallationJobResource().export()
        job = self.run_sheet(data.headers, *[tuple(r) for r in data])
        self.assertEqual(job.totals['skip'], 1, (job.totals, job.errors))
        slug = InstallationJob.objects.get().slug
        job = self.run_sheet(['slug', 'price'], (slug, '45000'))
        self.assertEqual(job.error_count, 0, job.errors)
        saved = InstallationJob.objects.get()
        self.assertEqual((saved.total_cost, saved.meta_title, saved.is_public, saved.installed_items.count()),
                         (Decimal('45000'), 'My SEO', True, 2))

    def test_bad_rows_are_reported_and_good_rows_saved(self):
        job = self.run_sheet(self.HEADERS, self.ROW, ('', '', 'Radio', ''), ('Mazda Demio', 'soon', 'Radio', ''),
                             ('Nissan Note', '', '', ''))
        self.assertEqual((job.error_count, InstallationJob.objects.count()), (2, 2), job.errors)
        self.assertEqual([e['row'] for e in job.errors], [3, 4])

    def test_admin_screens(self):
        self.client.force_login(User.objects.create_superuser('boss', 'b@x.com', 'pw'))
        InstallationJob.objects.create(vehicle_model='Prado {J150}')
        for name in ('changelist', 'transfer_import', 'transfer_export'):
            url = reverse(f'admin:installations_installationjob_{name}')
            with override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage',
                                   STATIC_URL='/static/'):
                self.assertEqual(self.client.get(url).status_code, 200, name)


class PrivacyTests(APITestCase):
    def setUp(self):
        self.public = InstallationJob.objects.create(vehicle_model='Prado', customer_name='Jane Doe',
                                                     customer_phone='0700', license_plate='KAA 1A')
        hidden = InstallationJob.objects.create(vehicle_model='Secret', is_public=False)
        InstalledItem.objects.create(job=hidden, name='Hidden amp')
        self.url = f'/api/installations/jobs/{self.public.slug}/'

    def test_visitors_see_no_customer_details_or_hidden_items(self):
        detail = self.client.get(self.url).data
        for name in ('customer_name', 'customer_phone', 'customer_email', 'license_plate'):
            self.assertNotIn(name, detail)
        self.assertEqual(self.client.get('/api/installations/items/').data['results'], [])
        self.assertEqual(self.client.get('/api/installations/jobs/?search=Jane').data['results'], [])

    def test_visitors_see_no_prices_or_technician(self):
        InstallationJob.objects.filter(pk=self.public.pk).update(technician='Otieno', parts_cost=500)
        InstalledItem.objects.create(job=self.public, name='Radio', unit_price=500)
        detail = self.client.get(self.url).data
        for name in ('technician', 'labour_cost', 'parts_cost', 'discount', 'total_cost'):
            self.assertNotIn(name, detail)
        listed = self.client.get('/api/installations/items/').data['results']
        for item in (detail['installed_items'][0], listed[0], self.client.get(self.url + 'items/').data[0]):
            self.assertNotIn('unit_price', item)
            self.assertNotIn('line_total', item)
        by_other = self.client.get('/api/installations/jobs/?technician=nobody').data['results']
        self.assertEqual(len(by_other), 1)  # ignored for visitors

        self.client.force_authenticate(User.objects.create_superuser('boss', 'b@x.com', 'pw'))
        staff = self.client.get(self.url).data
        self.assertEqual((staff['technician'], staff['installed_items'][0]['unit_price']), ('Otieno', '500.00'))
        added = self.client.post(self.url + 'add-item/', {'name': 'Amp', 'unit_price': '10'})
        self.assertEqual(added.data['unit_price'], '10.00')

    def test_staff_see_everything_and_item_actions_work(self):
        self.client.force_authenticate(User.objects.create_superuser('boss', 'b@x.com', 'pw'))
        self.assertEqual(self.client.get(self.url).data['customer_name'], 'Jane Doe')
        self.assertEqual(len(self.client.get('/api/installations/jobs/?search=Jane').data['results']), 1)
        self.assertEqual(self.client.get(self.url + 'items/').status_code, 200)
        self.assertEqual(self.client.post(self.url + 'add-item/', {'name': 'Amp'}).status_code, 201)


class InstallationQueryCountTest(APITestCase):
    """The job list must not query images once per job"""

    def add(self):
        job = InstallationJob.objects.create(vehicle_model='Vitz')
        InstallationImage.objects.create(job=job, image='a.jpg', image_type='after', order=0)
        InstallationImage.objects.create(job=job, image='b.jpg', image_type='after', order=1, is_primary=True)
        return job

    def fetch(self):
        with CaptureQueriesContext(connection) as queries:
            results = self.client.get('/api/installations/jobs/').data['results']
        return len(queries), results

    def test_query_count_does_not_grow_with_jobs(self):
        self.add()
        before = self.fetch()[0]
        self.add()
        self.add()
        count, results = self.fetch()
        self.assertEqual(count, before)
        for row in results:
            self.assertTrue(row['primary_after_image']['image'].endswith('b.jpg'))

