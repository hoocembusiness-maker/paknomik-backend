"""WhatsApp: one conversation per phone number."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry, WhatsAppMessage
from communication_hub.whatsapp import thread_key

ENTRY_MODELS = (WhatsAppMessage,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    number = f'+{obj.contact_number}'
    label = f'{obj.contact_name} ({number})' if obj.contact_name else number
    conversation = hub.upsert_conversation(
        thread_key(obj.contact_number),
        source_type=Conversation.Source.WHATSAPP,
        channel=Conversation.Channel.WHATSAPP,
        contact_label=label,
        subject=f'WhatsApp {number}',
    )
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.OUTBOUND if obj.is_outbound else HubEntry.Direction.INBOUND
        ),
        author=obj.sent_by,
        text=obj.body,
        occurred_at=obj.sent_at,
    )


def text(obj):
    return f'{obj.body}\n\n⚠ Non distribué par WhatsApp.' if obj.failed else obj.body


def file(obj):
    if not obj.media_type:
        return None
    return {'name': obj.media_name, 'type': obj.media_type}


def backfill():
    return WhatsAppMessage.objects.select_related('sent_by').order_by('sent_at', 'id')
