from django.apps import AppConfig


class CommunicationHubConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'communication_hub'
    verbose_name = 'Communication Hub'

    def ready(self):
        from communication_hub import signals

        signals.connect()
