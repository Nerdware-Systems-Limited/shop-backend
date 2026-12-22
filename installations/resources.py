"""
Spreadsheet import / export of installation jobs: one row per job.

    car                              items                                                  price
    Toyota Prado J150 2018           9" Android Radio @ 25000; 2 x Speakers; Rear camera    48,000

``car`` may be replaced by separate ``make`` / ``model`` / ``year`` columns. Every price is optional.
SEO fields are never touched, and new jobs are created hidden so they can be reviewed first.
"""
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from django.utils.text import slugify
from import_export import resources, fields

from products.models import Product
from products.transfer_registry import TransferConfig, register
from .models import InstallationJob, InstalledItem, VehicleMake

COLUMNS = (
    'slug', 'job_date', 'car', 'make', 'model', 'year', 'color', 'license_plate',
    'customer_name', 'customer_phone', 'customer_email', 'items', 'price', 'labour_cost',
    'technician', 'status', 'title', 'description',
)

HEADER_ALIASES = {
    'car_name': 'car', 'vehicle': 'car', 'vehicle_name': 'car',
    'vehicle_make': 'make', 'vehicle_model': 'model', 'vehicle_year': 'year',
    'colour': 'color', 'plate': 'license_plate', 'registration': 'license_plate', 'reg_no': 'license_plate',
    'customer': 'customer_name', 'phone': 'customer_phone', 'email': 'customer_email',
    'installed_items': 'items', 'devices': 'items',
    'total': 'price', 'amount': 'price', 'total_price': 'price',
    'labour': 'labour_cost', 'labor': 'labour_cost', 'date': 'job_date',
}

# Multi-word names first. Value = the make as it should be stored.
KNOWN_MAKES = {
    'land rover': 'Land Rover', 'range rover': 'Land Rover', 'mercedes-benz': 'Mercedes-Benz',
    'mercedes benz': 'Mercedes-Benz', 'mercedes': 'Mercedes-Benz', 'benz': 'Mercedes-Benz',
    'volkswagen': 'Volkswagen', 'vw': 'Volkswagen', 'bmw': 'BMW', **{m.lower(): m for m in (
        'Toyota', 'Nissan', 'Mazda', 'Mitsubishi', 'Subaru', 'Honda', 'Suzuki', 'Isuzu', 'Audi', 'Ford',
        'Hyundai', 'Kia', 'Lexus', 'Jeep', 'Volvo', 'Peugeot', 'Daihatsu', 'Hino', 'Chevrolet', 'Porsche')},
}

# First match wins, so the more specific words come first ("amplifier wiring kit" is wiring).
CATEGORY_KEYWORDS = (
    ('canbus', r'can\s?bus'), ('camera', r'camera|360|dash\s?cam'), ('equaliser', r'equali[sz]er|\beq\b'),
    ('crossover', r'cross\s?over'), ('wiring', r'wir|cable|fuse|harness|\bkit\b'),
    ('cabinet', r'cabinet|enclosure'), ('subwoofer', r'sub\b|subwoofer|\bwoofer'),
    ('amplifier', r'\bamp\b|amplifier'), ('speakers', r'speaker|tweeter|mid\s?range'),
    ('head_unit', r'radio|head\s?unit|android|stereo|player'),
)

MONEY = re.compile(r'^(?:ksh?s?\.?|kes)?\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?\s*(?:/[-=])?$', re.I)
ITEM_PRICE = re.compile(r'^(?P<name>.+?)\s*[@=]\s*(?P<price>[^@=]+)$')
ITEM_QTY = re.compile(r'^(?P<qty>\d{1,2})\s*[x×*]\s+(?!\d)(?P<name>.+)$', re.I)
YEAR = re.compile(r'\b(19[89]\d|20[0-4]\d)\b')


def _text(row, column):
    value = row.get(column)
    return '' if value is None else str(value).strip()


def parse_money(value, column='price'):
    """None when blank; accepts 25000, "25,000", "KSh 25,000.50", "25000/-"."""
    text = '' if value is None else str(value).strip()
    if not text:
        return None
    if isinstance(value, (int, float, Decimal)) and value >= 0:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    match = MONEY.match(text)
    if not match:
        raise ValueError(f'{column}: "{text}" is not an amount')
    try:
        return Decimal(match.group(1).replace(',', '') + (match.group(2) or '')).quantize(Decimal('0.01'))
    except InvalidOperation:
        raise ValueError(f'{column}: "{text}" is too large')


def parse_items(value):
    """``name @ price; 2 x name`` – separated by ";", "|" or new lines."""
    items = []
    for entry in re.split(r'[;|\n\r]+', str(value or '')):
        entry = entry.strip(' \t,')
        if not entry:
            continue
        price = None
        priced = ITEM_PRICE.match(entry)
        if priced:
            entry, price = priced['name'], parse_money(priced['price'], f'items ({priced["name"]})')
        quantity = 1
        counted = ITEM_QTY.match(entry)
        if counted:
            quantity, entry = int(counted['qty']), counted['name']
        if not quantity:
            raise ValueError(f'items: quantity of "{entry}" is 0')
        items.append({'name': entry.strip()[:255], 'quantity': quantity, 'unit_price': price})
    return items


def parse_car(text):
    """Split "Toyota Prado J150 2018" into (make, model, year). Unknown makes stay part of the model."""
    year = None
    found = YEAR.findall(text)
    if found:
        year = int(found[-1])
        text = ' '.join(text.rsplit(found[-1], 1))
    text = ' '.join(text.split()).strip(' ,-()')
    known = {**KNOWN_MAKES, **{m.lower(): m for m in VehicleMake.objects.values_list('name', flat=True)}}
    lower = text.lower()
    for alias in sorted(known, key=len, reverse=True):
        if lower == alias or lower.startswith(alias + ' '):
            # "Range Rover Sport": the alias is also part of the model name
            model = text if alias == 'range rover' else text[len(alias):].strip(' ,-')
            return known[alias], model, year
    return '', text, year


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or '').strip()
    if not text:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f'job_date: "{text}" – use YYYY-MM-DD or DD/MM/YYYY')


def guess_category(name):
    for category, pattern in CATEGORY_KEYWORDS:
        if re.search(pattern, name, re.I):
            return category
    return 'other'


def match_product(name):
    """Link to the catalogue only on an exact, unambiguous SKU or name."""
    for lookup in ('sku__iexact', 'name__iexact'):
        found = list(Product.objects.filter(**{lookup: name})[:2])
        if len(found) == 1:
            return found[0]
    return None


def vehicle_of(row):
    """(make, model, year) from the separate columns, falling back to ``car``."""
    make, model, year = parse_car(_text(row, 'car')) if _text(row, 'car') else ('', '', None)
    make = _text(row, 'make') or make
    model = _text(row, 'model') or model
    raw_year = _text(row, 'year')
    if raw_year:
        try:
            year = int(float(raw_year))
        except ValueError:
            raise ValueError(f'year: "{raw_year}" is not a year')
        if not 1950 <= year <= timezone.now().year + 1:
            raise ValueError(f'year: {year} is out of range')
    return make, model, year


def _item_key(items):
    return Counter((i['name'].lower(), i['quantity']) for i in items)


def _stored_items(job):
    if not job.pk:
        return []
    return [{'name': i.name, 'quantity': i.quantity, 'unit_price': i.unit_price}
            for i in job.installed_items.all()]


def _snapshot(job, items):
    values = [getattr(job, f.attname) for f in job._meta.concrete_fields if f.name != 'updated_at']
    return values, sorted((i['name'], i['quantity'], i['unit_price'] or 0) for i in items)


class InstallationJobResource(resources.ModelResource):
    # attribute=None: values are applied together in import_instance, because they depend on each other.
    locals().update({name: fields.Field(column_name=name) for name in COLUMNS})

    class Meta:
        model = InstallationJob
        fields = COLUMNS
        export_order = COLUMNS
        import_id_fields = ('slug',)
        skip_unchanged = True
        report_skipped = True

    # ── export ───────────────────────────────────────────────────────────────
    def dehydrate_slug(self, job):
        return job.slug

    def dehydrate_job_date(self, job):
        return job.job_date.isoformat() if job.job_date else ''

    def dehydrate_car(self, job):
        return ''  # make / model / year carry it; the column is there for hand-written sheets

    def dehydrate_make(self, job):
        return job.vehicle_make.name if job.vehicle_make else ''

    def dehydrate_model(self, job):
        return job.vehicle_model

    def dehydrate_year(self, job):
        return job.vehicle_year or ''

    def dehydrate_color(self, job):
        return job.vehicle_color

    def dehydrate_license_plate(self, job):
        return job.license_plate

    def dehydrate_customer_name(self, job):
        return job.customer_name

    def dehydrate_customer_phone(self, job):
        return job.customer_phone

    def dehydrate_customer_email(self, job):
        return job.customer_email

    def dehydrate_items(self, job):
        parts = []
        for item in job.installed_items.all():
            text = f'{item.quantity} x {item.name}' if item.quantity != 1 else item.name
            if item.unit_price is not None:
                text += f' @ {item.unit_price}'
            parts.append(text)
        return '; '.join(parts)

    def dehydrate_price(self, job):
        return str(job.total_cost) if job.total_cost else ''

    def dehydrate_labour_cost(self, job):
        return str(job.labour_cost) if job.labour_cost else ''

    def dehydrate_technician(self, job):
        return job.technician

    def dehydrate_status(self, job):
        return job.status

    def dehydrate_title(self, job):
        return job.title

    def dehydrate_description(self, job):
        return job.description

    # ── import ───────────────────────────────────────────────────────────────
    def before_import(self, dataset, **kwargs):
        if 'slug' not in (dataset.headers or []):
            dataset.append_col([''] * len(dataset), header='slug')

    def get_instance(self, instance_loader, row):
        """Match by slug (from an export); otherwise an identical job already on file."""
        slug = _text(row, 'slug')
        if slug:
            job = InstallationJob.objects.filter(slug=slug).first()
            if job is None:
                raise ValueError(f'slug: no job "{slug}" (leave it blank to create a new one)')
            return job

        make, model, year = vehicle_of(row)
        items = parse_items(row.get('items'))
        candidates = InstallationJob.objects.filter(vehicle_model__iexact=model, vehicle_year=year)
        candidates = (candidates.filter(vehicle_make__name__iexact=make) if make
                      else candidates.filter(vehicle_make__isnull=True))
        for column, field in (('license_plate', 'license_plate'), ('customer_phone', 'customer_phone'),
                              ('customer_name', 'customer_name')):
            candidates = candidates.filter(**{f'{field}__iexact': _text(row, column)})
        job_date = parse_date(row.get('job_date'))
        if job_date:
            candidates = candidates.filter(job_date=job_date)
        for job in candidates:
            if _item_key(_stored_items(job)) == _item_key(items):
                return job
        return None

    def import_instance(self, instance, row, **kwargs):
        is_new = instance.pk is None
        make, model, year = vehicle_of(row)
        if make:
            found = VehicleMake.objects.filter(name__iexact=make).first()
            instance.vehicle_make = found or VehicleMake.objects.create(name=make, slug=slugify(make))
        if model:
            instance.vehicle_model = model[:100]
        if year:
            instance.vehicle_year = year
        if is_new and not instance.vehicle_model:
            raise ValueError('car / model: say which vehicle this was')

        # A blank cell never erases what is already stored.
        for column, field in (('color', 'vehicle_color'), ('license_plate', 'license_plate'),
                              ('customer_name', 'customer_name'), ('customer_phone', 'customer_phone'),
                              ('customer_email', 'customer_email'), ('technician', 'technician'),
                              ('title', 'title'), ('description', 'description')):
            if _text(row, column):
                setattr(instance, field, _text(row, column))
        status = _text(row, 'status').lower().replace(' ', '_')
        if status:
            if status not in dict(InstallationJob.STATUS_CHOICES):
                raise ValueError(f'status: use one of {", ".join(dict(InstallationJob.STATUS_CHOICES))}')
            instance.status = status
        job_date = parse_date(row.get('job_date'))
        if job_date:
            instance.job_date = job_date
        elif is_new:
            instance.job_date = timezone.localdate()
        if is_new:
            instance.is_public = False

        new_items = parse_items(row.get('items'))
        stored = _stored_items(instance)
        if new_items:
            # Keep known unit prices when the sheet lists an item without one.
            old_prices = {i['name'].lower(): i['unit_price'] for i in stored}
            for item in new_items:
                if item['unit_price'] is None:
                    item['unit_price'] = old_prices.get(item['name'].lower())
        instance._new_items = new_items or None
        self._apply_costs(instance, new_items or stored,
                          parse_money(row.get('price')), parse_money(row.get('labour_cost'), 'labour_cost'),
                          items_changed=bool(new_items) and _snapshot(instance, new_items)[1]
                          != _snapshot(instance, stored)[1])
        instance.full_clean(exclude=['slug', 'title', 'vehicle_make'], validate_unique=False)

    @staticmethod
    def _apply_costs(job, items, price, labour, items_changed):
        """Keep ``total_cost == price`` whenever a price is given; otherwise add up what is priced."""
        if price is None and labour is None and not items_changed:
            return
        priced = [i['unit_price'] * i['quantity'] for i in items if i['unit_price'] is not None]
        if labour is not None:
            job.labour_cost = labour
        parts = sum(priced, Decimal('0.00'))
        if price is None:
            if priced:
                job.parts_cost = parts
            return
        if price >= parts + job.labour_cost:
            job.parts_cost, job.discount = price - job.labour_cost, Decimal('0.00')
        else:
            job.parts_cost, job.discount = parts, parts + job.labour_cost - price

    def skip_row(self, instance, original, row, import_validation_errors=None):
        if not original.pk or import_validation_errors:
            return False
        stored = _stored_items(original)
        new = instance._new_items if instance._new_items is not None else stored
        return _snapshot(instance, new) == _snapshot(original, stored)

    def after_save_instance(self, instance, row, **kwargs):
        items = getattr(instance, '_new_items', None)
        if items is None:
            return
        old = {i.name.lower(): i for i in instance.installed_items.all()}
        instance.installed_items.all().delete()
        for order, item in enumerate(items):
            before = old.get(item['name'].lower())
            product = before.product if before else match_product(item['name'])
            InstalledItem.objects.create(
                job=instance, product=product, order=order,
                category=before.category if before else guess_category(item['name']),
                notes=before.notes if before else '', **item)


register(TransferConfig(
    key='installations.installationjob', resource_class=InstallationJobResource, noun='installation jobs',
    required_columns=(('car', 'model', 'slug'),), notification_type='installation',
    match_on='slug, or the same vehicle, customer and items',
    header_aliases=HEADER_ALIASES, select_related=('vehicle_make',), prefetch_related=('installed_items',),
    import_hint='One row per job. items: "name @ price; 2 x name" separated by ; and every price is optional. '
                'price is the job total. Dates are YYYY-MM-DD or DD/MM/YYYY (blank = today). '
                'New jobs are created hidden: tick "Is public" once the SEO is done.',
    example={'car': 'Toyota Prado J150 2018', 'job_date': '2026-12-01', 'color': 'Grey',
             'items': '9" Android Radio @ 25000; 2 x Door Speakers @ 4500; Reverse Camera', 'price': '42000'},
))
