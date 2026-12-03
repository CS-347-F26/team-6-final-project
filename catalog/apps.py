from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = "catalog"

    # Connect the signal handlers (profile picture cleanup)
    def ready(self):
        from . import signals  # noqa: F401
