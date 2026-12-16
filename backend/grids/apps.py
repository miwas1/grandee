from django.apps import AppConfig


class GridsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "grids"
    verbose_name = "Grandee architectural grids"

    def ready(self) -> None:
        from . import signals  # noqa: F401  (connects receivers)
