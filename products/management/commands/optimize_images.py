import os
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from PIL import Image, UnidentifiedImageError

from backend.images import MAX_DIMENSION, encode_webp
from installations.models import InstallationImage, InstallationJob, InstallationVideo, VehicleMake
from products.models import Brand, Category, Product, ProductImage

TARGETS = {
    'brand': (Brand, 'logo'),
    'category': (Category, 'image'),
    'productimage': (ProductImage, 'image'),
    'product-og': (Product, 'og_image'),
    'vehicle-make': (VehicleMake, 'logo'),
    'installation-og': (InstallationJob, 'og_image'),
    'installation-image': (InstallationImage, 'image'),
    'installation-video-thumb': (InstallationVideo, 'thumbnail'),
}


class Command(BaseCommand):
    help = 'Re-encode existing images as WebP (max %d px) and repoint the database rows at them' % MAX_DIMENSION

    def add_arguments(self, parser):
        parser.add_argument('--only', choices=sorted(TARGETS), nargs='+', help='Limit to these targets')
        parser.add_argument('--max-dimension', type=int, default=MAX_DIMENSION)
        parser.add_argument('--limit', type=int, help='Stop after converting this many images')
        parser.add_argument('--dry-run', action='store_true', help='Report what would change without writing')
        parser.add_argument('--delete-old', action='store_true',
                            help='Delete the original file after its row is repointed (default: keep it)')

    def handle(self, *args, **opts):
        converted = skipped = failed = saved_bytes = 0
        limit = opts['limit']

        for key in opts['only'] or TARGETS:
            model, field_name = TARGETS[key]
            qs = model.objects.exclude(**{field_name: ''}).exclude(**{f'{field_name}__isnull': True})
            self.stdout.write(f'\n{key}: {qs.count()} rows')

            for obj in qs.iterator():
                if limit is not None and converted >= limit:
                    break
                field_file = getattr(obj, field_name)
                try:
                    with field_file.storage.open(field_file.name, 'rb') as fh:
                        raw = fh.read()
                    with Image.open(BytesIO(raw)) as img:
                        already_ok = img.format == 'WEBP' and max(img.size) <= opts['max_dimension']
                    if already_ok:
                        skipped += 1
                        continue

                    data = encode_webp(BytesIO(raw), opts['max_dimension'])
                    # A re-encode that isn't smaller isn't worth a new file (e.g. tiny WebP/PNG icons)
                    if len(data) >= len(raw) and not field_file.name.lower().endswith(('.png', '.jpg', '.jpeg')):
                        skipped += 1
                        continue

                    self.stdout.write(f'  {field_file.name}: {len(raw):,} -> {len(data):,} bytes')
                    saved_bytes += len(raw) - len(data)
                    converted += 1
                    if opts['dry_run']:
                        continue

                    old_name = field_file.name
                    stem = os.path.splitext(os.path.basename(old_name))[0]
                    new_name = field_file.storage.save(
                        os.path.join(os.path.dirname(old_name), f'{stem}.webp'), ContentFile(data))
                    # update() so we skip save signals and don't bump updated_at
                    model.objects.filter(pk=obj.pk).update(**{field_name: new_name})
                    if opts['delete_old']:
                        field_file.storage.delete(old_name)
                except (UnidentifiedImageError, OSError, ValueError, FileNotFoundError) as exc:
                    failed += 1
                    self.stderr.write(f'  FAILED {field_file.name}: {exc}')

        verb = 'Would convert' if opts['dry_run'] else 'Converted'
        self.stdout.write(self.style.SUCCESS(
            f'\n{verb} {converted}, skipped {skipped}, failed {failed}; '
            f'saving {saved_bytes / 1_048_576:.1f} MB'))
