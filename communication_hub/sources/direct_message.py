"""Buyer ↔ supplier messages: one conversation per (supplier, buyer) pair."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import Message

ENTRY_MODELS = (Message,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    supplier = obj.supplier
    conversation = hub.upsert_conversation(
        f'direct:{supplier.pk}:{obj.buyer_id}',
        source_type=Conversation.Source.DIRECT,
        supplier=supplier,
        contact_user=obj.buyer,
        contact_label=hub.user_label(obj.buyer),
        subject=f'Échange avec {supplier.company_name}'[:255],
    )
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.INBOUND
            if obj.sender_id == obj.buyer_id
            else HubEntry.Direction.OUTBOUND
        ),
        author=obj.sender,
        text=obj.content,
        occurred_at=obj.created_at,
    )


def text(obj):
    return obj.content


def backfill():
    return Message.objects.select_related('supplier', 'buyer', 'sender').order_by('id')
