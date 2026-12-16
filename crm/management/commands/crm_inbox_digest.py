from django.core.management.base import BaseCommand

from crm import email_alerts


class Command(BaseCommand):
    help = 'Send the grouped alert e-mails that were held back (run every 5 minutes).'

    def handle(self, *args, **options):
        sent = email_alerts.send_pending()
        self.stdout.write(f'{sent} e-mail(s) sent.')
