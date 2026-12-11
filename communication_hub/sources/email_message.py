"""Mails received on SpaceMail: one conversation per mail thread."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, EmailMessage, HubEntry

ENTRY_MODELS = (EmailMessage,)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    # Subject and contact come from the first mail; later replies do not change them.
    conversation = Conversation.objects.filter(thread_key=obj.thread_key).first()
    if conversation is None:
        conversation = hub.upsert_conversation(
            obj.thread_key,
            source_type=Conversation.Source.EMAIL,
            channel=Conversation.Channel.EMAIL,
            # A sender address can be forged: it is never used to match an account.
            contact_label=_contact_label(obj),
            subject=obj.subject,
        )
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.OUTBOUND if obj.is_outbound else HubEntry.Direction.INBOUND
        ),
        author=obj.sent_by,
        text=obj.body or obj.subject,
        occurred_at=obj.sent_at,
    )


def _contact_label(obj) -> str:
    if obj.is_outbound:
        return obj.to_addresses.split(',')[0].strip()[:255]
    if obj.from_name:
        return f'{obj.from_name} <{obj.from_address}>'[:255]
    return obj.from_address


def text(obj):
    if not obj.attachment_names:
        return obj.body
    names = ', '.join(obj.attachment_names)
    return f'{obj.body}\n\nPièces jointes (à ouvrir dans SpaceMail) : {names}'.strip()


def backfill():
    return EmailMessage.objects.order_by('sent_at', 'id')
