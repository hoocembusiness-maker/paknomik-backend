"""Technical support threads. A thread appears once it has a message."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import SupportConversation, SupportMessage

ENTRY_MODELS = (SupportMessage,)
STATUS_MODELS = (SupportConversation,)


def _key(conversation_id):
    return f'support:{conversation_id}'


def _status(thread):
    if thread.status == SupportConversation.Status.CLOSED:
        return Conversation.Status.CLOSED
    return Conversation.Status.OPEN


@transaction.atomic
def ingest(obj):
    if isinstance(obj, SupportConversation):
        existing = Conversation.objects.filter(thread_key=_key(obj.pk)).first()
        if existing:
            hub.update_conversation(existing, status=_status(obj), subject=obj.subject)
        return
    thread = obj.conversation
    conversation = hub.upsert_conversation(
        _key(thread.pk),
        source_type=Conversation.Source.SUPPORT,
        contact_user=thread.user,
        contact_label=hub.user_label(thread.user),
        subject=thread.subject,
        status=_status(thread),
    )
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.OUTBOUND if obj.is_staff_reply else HubEntry.Direction.INBOUND
        ),
        author=obj.sender,
        text=obj.content,
        occurred_at=obj.created_at,
    )


def text(obj):
    return obj.content


def backfill():
    return SupportMessage.objects.select_related('conversation__user', 'sender').order_by('id')
