from django.apps import AppConfig


class CrmConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'crm'
    verbose_name = 'CRM (espace fournisseur)'

    def ready(self):
        from crm import signals

        signals.connect()
