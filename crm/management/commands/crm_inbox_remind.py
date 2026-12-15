from django.core.management.base import BaseCommand

from crm import inbox


class Command(BaseCommand):
    help = 'Alert the team about customers who have waited more than 24 hours for an answer.'

    def handle(self, *args, **options):
        sent = inbox.notify_unanswered()
        self.stdout.write(f'{sent} alert(s) created.')
