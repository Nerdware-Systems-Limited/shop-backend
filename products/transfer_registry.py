"""
What can be imported / exported in the background.

Each app describes its models with a ``TransferConfig`` (next to its resources) and registers it here.
The admin screens (``admin_transfers``) and the Celery job (``transfers``) are driven entirely by it.
"""
from dataclasses import dataclass, field
from importlib import import_module

DEFAULT_KEY = 'products.product'  # jobs created before other models were supported carry no key
_MODULES = ('products.resources', 'orders.resources', 'installations.resources')
_registry = {}


@dataclass(frozen=True)
class TransferConfig:
    key: str                      # "app_label.model_name"
    resource_class: type
    noun: str                     # plural, lower case: "products"
    can_import: bool = True
    # Each entry is a tuple of alternatives: the sheet needs at least one column from every tuple.
    required_columns: tuple = ()
    match_on: str = ''            # how rows are matched to existing records (shown to the user)
    import_hint: str = ''
    example: dict = field(default_factory=dict)
    field_groups: tuple = ()
    select_related: tuple = ()
    prefetch_related: tuple = ()
    has_images: bool = False
    notification_type: str = 'product'
    header_aliases: dict = field(default_factory=dict)  # accepted spellings -> column name


def register(config):
    _registry[config.key] = config
    return config


def get_config(key):
    for module in _MODULES:
        import_module(module)
    return _registry[key or DEFAULT_KEY]
