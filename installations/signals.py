from backend.images import register_image_optimizer

from .models import InstallationImage, InstallationJob, InstallationVideo, VehicleMake

# Downscale + WebP-encode uploaded images (see backend/images.py)
register_image_optimizer(VehicleMake, 'logo')
register_image_optimizer(InstallationJob, 'og_image')
register_image_optimizer(InstallationImage, 'image')
register_image_optimizer(InstallationVideo, 'thumbnail')
