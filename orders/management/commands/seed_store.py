"""Seed the reference data checkout needs on an empty database.

    python manage.py seed_store            # idempotent: safe to re-run
    python manage.py import_soundwave      # products/categories/brands (separate command)

Creates: a primary Warehouse (managed by the first superuser), standard ShippingMethods
(+ a few example branches) and, if the MPESA_* env vars are set, a default sandbox/production
MpesaConfiguration. Run it BEFORE import_soundwave so product stock is allocated to the warehouse.
"""
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from inventory.models import Warehouse
from orders.models import ShippingBranch, ShippingMethod
from payments.models import MpesaConfiguration

SHIPPING_METHODS = [
    dict(code='pickup', name='Store Pickup', carrier='SoundWave Audio', cost=Decimal('0'),
         estimated_days_min=0, estimated_days_max=1, description='Collect from our Nairobi shop.'),
    dict(code='nairobi-standard', name='Nairobi Standard', carrier='SoundWave Courier', cost=Decimal('300'),
         free_shipping_threshold=Decimal('15000'), estimated_days_min=1, estimated_days_max=2,
         description='Delivery within Nairobi.'),
    dict(code='countrywide', name='Countrywide Courier', carrier='G4S Kenya', cost=Decimal('600'),
         free_shipping_threshold=Decimal('30000'), estimated_days_min=2, estimated_days_max=5,
         description='Delivery to major towns countrywide.'),
]

# (method code, branch, rate, fuel_surcharge, vat) - EXAMPLE rates, edit in admin
BRANCHES = [
    ('countrywide', 'Mombasa', '450', '45', '79.20'),
    ('countrywide', 'Kisumu', '420', '42', '73.92'),
    ('countrywide', 'Nakuru', '350', '35', '61.60'),
    ('countrywide', 'Eldoret', '420', '42', '73.92'),
]


class Command(BaseCommand):
    help = 'Seed warehouse, shipping methods and M-Pesa configuration for an empty database.'

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()
        manager = User.objects.filter(is_superuser=True).order_by('pk').first()
        if manager is None:
            raise CommandError('Create a superuser first: python manage.py createsuperuser')

        warehouse, created = Warehouse.objects.get_or_create(
            code='MAIN',
            defaults=dict(name='Main Warehouse', manager=manager, is_primary=True, priority=100),
        )
        self.stdout.write(f"Warehouse {warehouse.name}: {'created' if created else 'exists'}")

        methods = {}
        for spec in SHIPPING_METHODS:
            spec = dict(spec)
            method, created = ShippingMethod.objects.get_or_create(code=spec.pop('code'), defaults=spec)
            methods[method.code] = method
            self.stdout.write(f"ShippingMethod {method.code}: {'created' if created else 'exists'}")

        for code, branch, rate, fuel, vat in BRANCHES:
            rate, fuel, vat = Decimal(rate), Decimal(fuel), Decimal(vat)
            ShippingBranch.objects.get_or_create(
                shipping_method=methods[code], branch=branch,
                defaults=dict(rate=rate, fuel_surcharge=fuel, vat=vat, total=rate + fuel + vat),
            )

        cfg = settings.MPESA_CONFIG
        if cfg['CONSUMER_KEY'] and cfg['CALLBACK_URL']:
            prod = cfg['ENVIRONMENT'] == 'production'
            mpesa, created = MpesaConfiguration.objects.update_or_create(
                name=f"Default ({cfg['ENVIRONMENT']})",
                defaults=dict(
                    environment=cfg['ENVIRONMENT'], consumer_key=cfg['CONSUMER_KEY'],
                    consumer_secret=cfg['CONSUMER_SECRET'], business_short_code=cfg['BUSINESS_SHORT_CODE'],
                    passkey=cfg['PASSKEY'], callback_url=cfg['CALLBACK_URL'], timeout_url=cfg['TIMEOUT_URL'],
                    api_base_url='https://api.safaricom.co.ke' if prod else 'https://sandbox.safaricom.co.ke',
                    is_active=True, is_default=True,
                ),
            )
            self.stdout.write(f"MpesaConfiguration {mpesa.name}: {'created' if created else 'updated'}")
        else:
            self.stdout.write(self.style.WARNING('MPESA_* env vars not set - skipped MpesaConfiguration'))

        if not settings.MPESA_WEBHOOK_SECRET and not settings.DEBUG:
            self.stdout.write(self.style.WARNING('MPESA_WEBHOOK_SECRET is unset: payment callbacks will be rejected'))
        self.stdout.write(self.style.SUCCESS('Done. Next: python manage.py import_soundwave'))
