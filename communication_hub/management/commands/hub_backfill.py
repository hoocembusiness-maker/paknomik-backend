"""Index existing conversations. Safe to run again: rows are updated, not duplicated."""

from django.core.management.base import BaseCommand

from communication_hub.models import Conversation, HubEntry
from communication_hub.sources import ADAPTERS


class Command(BaseCommand):
    help = 'Index existing platform conversations in the Communication Hub.'

    def handle(self, *args, **options):
        for adapter in ADAPTERS:
            name = adapter.__name__.rsplit('.', 1)[-1]
            count = 0
            for row in adapter.backfill():
                adapter.ingest(row)
                count += 1
            self.stdout.write(f'{name}: {count} source rows')
        self.stdout.write(
            self.style.SUCCESS(
                f'{Conversation.objects.count()} conversations, '
                f'{HubEntry.objects.count()} entries.'
            )
        )
