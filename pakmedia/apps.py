from django.apps import AppConfig


class PakmediaConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'pakmedia'

    def ready(self):
        from pakmedia import signals  # noqa: F401
