"""Internal notes written by staff inside the Hub."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import HubEntry, InternalNote

ENTRY_MODELS = (InternalNote,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    hub.add_entry(
        obj.conversation,
        obj,
        kind=HubEntry.Kind.NOTE,
        direction=HubEntry.Direction.INTERNAL,
        author=obj.author,
        text=obj.body,
        occurred_at=obj.created_at,
    )


def text(obj):
    return obj.body


def backfill():
    return InternalNote.objects.select_related('conversation', 'author').order_by('id')
