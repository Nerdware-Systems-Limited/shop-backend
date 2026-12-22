from storages.backends.s3boto3 import S3StaticStorage


class ShortCacheStaticStorage(S3StaticStorage):
    """
    Static files keep their names when edited (custom_admin.css, logo.png, ...), so they can't use the
    year-long immutable cache that is safe for uniquely named media uploads (AWS_S3_OBJECT_PARAMETERS).
    """

    def __init__(self, **settings):
        settings.setdefault('object_parameters', {'CacheControl': 'public, max-age=3600'})
        super().__init__(**settings)
