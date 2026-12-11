"""Private PakMedia messages between a buyer and a Premium supplier."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from pakmedia.models import PrivateMessage

ENTRY_MODELS = (PrivateMessage,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    thread = obj.thread
    conversation = hub.upsert_conversation(
        f'pmthread:{thread.pk}',
        source_type=Conversation.Source.PAKMEDIA_THREAD,
        supplier=thread.supplier,
        contact_user=thread.buyer,
        contact_label=hub.user_label(thread.buyer),
        subject=f'PakMedia — {thread.post.title}'[:255],
    )
    hub.add_link(conversation, thread.post, label=thread.post.title)
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.INBOUND
            if obj.sender_id == thread.buyer_id
            else HubEntry.Direction.OUTBOUND
        ),
        author=obj.sender,
        text=obj.body,
        occurred_at=obj.created_at,
    )


def text(obj):
    return obj.body


def backfill():
    return PrivateMessage.objects.select_related(
        'thread__buyer', 'thread__supplier', 'thread__post', 'sender'
    ).order_by('id')
