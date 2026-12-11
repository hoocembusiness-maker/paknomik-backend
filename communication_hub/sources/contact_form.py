"""Public "Contactez-nous" form: one message per conversation."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.contact_models import ContactMessage

ENTRY_MODELS = (ContactMessage,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    handled = obj.status == ContactMessage.Status.HANDLED
    conversation = hub.upsert_conversation(
        f'contact:{obj.pk}',
        source_type=Conversation.Source.CONTACT_FORM,
        contact_user=obj.user,
        # What the visitor typed: it is never used to match an account.
        contact_label=obj.contact[:255],
        subject=obj.subject,
        status=Conversation.Status.CLOSED if handled else Conversation.Status.OPEN,
    )
    hub.add_entry(
        conversation,
        obj,
        direction=HubEntry.Direction.INBOUND,
        author=obj.user,
        text=obj.message,
        occurred_at=obj.created_at,
    )


def text(obj):
    return obj.message


def backfill():
    return ContactMessage.objects.select_related('user').order_by('id')
