"""Messenger and Instagram: one conversation per person."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry, SocialMessage

ENTRY_MODELS = (SocialMessage,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    platform = obj.get_platform_display()
    label = obj.contact_name or f'Contact {platform} …{obj.contact_id[-4:]}'
    conversation = hub.upsert_conversation(
        f'{obj.platform}:{obj.contact_id}',
        source_type=obj.platform,
        channel=obj.platform,
        contact_label=label,
        subject=f'{platform} — {label}'[:255],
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
    return obj.body


def backfill():
    return SocialMessage.objects.select_related('sent_by').order_by('sent_at', 'id')
