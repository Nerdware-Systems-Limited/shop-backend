import logging
import os
from io import BytesIO

from django.core.files.base import ContentFile
from django.db.models.signals import pre_save
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

MAX_DIMENSION = 1600
WEBP_QUALITY = 82


def encode_webp(fileobj, max_dimension=MAX_DIMENSION):
    """Return WebP bytes of the image in `fileobj`, downscaled to `max_dimension` px (alpha preserved)."""
    with Image.open(fileobj) as img:
        img = ImageOps.exif_transpose(img)
        img.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
        if img.mode not in ('RGB', 'RGBA'):
            img = img.convert('RGBA' if 'transparency' in img.info or img.mode in ('LA', 'P') else 'RGB')
        buffer = BytesIO()
        img.save(buffer, format='WEBP', quality=WEBP_QUALITY, method=6)
        return buffer.getvalue()


def optimize_image_field(instance, field_name, max_dimension=MAX_DIMENSION):
    """
    Downscale a freshly uploaded image to `max_dimension` px on its longest side and
    re-encode it as WebP (alpha preserved). Only touches uncommitted uploads, so saving
    an existing row never re-encodes. Falls back to the original file on any failure.
    """
    field_file = getattr(instance, field_name, None)
    if not field_file or getattr(field_file, '_committed', True):
        return

    try:
        field_file.file.seek(0)
        data = encode_webp(field_file.file, max_dimension)
    except (UnidentifiedImageError, OSError, ValueError):
        logger.warning('Could not optimize %s.%s; keeping original', type(instance).__name__, field_name, exc_info=True)
        return

    stem = os.path.splitext(os.path.basename(field_file.name))[0]
    field_file.save(f'{stem}.webp', ContentFile(data), save=False)


def register_image_optimizer(model, *field_names):
    """Optimize the given ImageFields of `model` whenever a new file is uploaded."""

    def handler(sender, instance, **kwargs):
        for name in field_names:
            optimize_image_field(instance, name)

    pre_save.connect(handler, sender=model, weak=False, dispatch_uid=f'optimize_images_{model._meta.label}')
