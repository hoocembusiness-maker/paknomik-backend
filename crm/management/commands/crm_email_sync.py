"""Read new mail for every connected supplier mailbox. Meant to run every minute or so."""

from django.core.management.base import BaseCommand

from crm import email_channel
from crm.models import ChannelAccount


class Command(BaseCommand):
    help = 'Fetch new e-mails for every connected supplier mailbox.'

    def handle(self, *args, **options):
        total = 0
        accounts = ChannelAccount.objects.exclude(
            status=ChannelAccount.Status.DISABLED
        ).select_related('supplier', 'owner')
        for account in accounts:
            total += email_channel.sync_account(account)
        self.stdout.write(f'{total} e-mail(s) stored.')
