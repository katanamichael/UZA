from django.apps import AppConfig
from importlib import import_module


class FinanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "finance"

    def ready(self):
        # Register login/logout handlers so session tracking stays in sync with Django auth.
        import_module(f"{self.name}.signals")
