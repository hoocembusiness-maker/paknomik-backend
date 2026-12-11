"""Writes the index. Every function is idempotent so signals and backfill can re-run."""

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from communication_hub.models import Conversation, ConversationLink, HubEntry

PREVIEW_LENGTH = 200


def user_label(user) -> str:
    if user is None:
        return ''
    label = user.company_name or user.get_full_name() or user.email or user.username
    return label[:255]


def upsert_conversation(thread_key, *, source_type, **fields) -> Conversation:
    """Create the conversation, or refresh the given fields on the existing one."""
    conversation, created = Conversation.objects.get_or_create(
        thread_key=thread_key, defaults={'source_type': source_type, **fields}
    )
    if not created:
        update_conversation(conversation, **fields)
    return conversation


def update_conversation(conversation, **fields):
    changed = [name for name, value in fields.items() if getattr(conversation, name) != value]
    if not changed:
        return
    for name in changed:
        setattr(conversation, name, fields[name])
    conversation.save(update_fields=[*changed, 'updated_at'])


def add_entry(conversation, source, *, direction, text, occurred_at, author=None,
              kind=HubEntry.Kind.MESSAGE) -> HubEntry:
    entry, created = HubEntry.objects.update_or_create(
        source_content_type=ContentType.objects.get_for_model(source),
        source_object_id=source.pk,
        kind=kind,
        defaults={
            'conversation': conversation,
            'direction': direction,
            'author': author,
            'preview': ' '.join((text or '').split())[:PREVIEW_LENGTH],
            'occurred_at': occurred_at,
        },
    )
    refresh_activity(conversation)
    if created and direction == HubEntry.Direction.INBOUND:
        _reopen(conversation)
    return entry


def _reopen(conversation):
    """A new message reopens a conversation whose status only the Hub knows."""
    if (
        conversation.source_type in Conversation.HUB_STATUS_SOURCES
        and conversation.status == Conversation.Status.CLOSED
    ):
        update_conversation(conversation, status=Conversation.Status.OPEN)


def add_link(conversation, target, label=''):
    ConversationLink.objects.update_or_create(
        conversation=conversation,
        target_content_type=ContentType.objects.get_for_model(target),
        target_object_id=target.pk,
        defaults={'label': label[:255]},
    )


def refresh_activity(conversation):
    """Recompute the activity dates from the entries, whatever order they arrived in."""
    entries = conversation.entries.exclude(kind=HubEntry.Kind.NOTE).order_by('-occurred_at')
    latest = entries.values_list('occurred_at', flat=True).first()
    if latest is None:
        return
    inbound = (
        entries.filter(direction=HubEntry.Direction.INBOUND)
        .values_list('occurred_at', flat=True)
        .first()
    )
    update_conversation(conversation, last_message_at=latest, last_inbound_at=inbound)


@transaction.atomic
def remove_source(model, object_id):
    """Drop the index of a deleted source row, and conversations left empty."""
    entries = HubEntry.objects.filter(
        source_content_type=ContentType.objects.get_for_model(model),
        source_object_id=object_id,
    )
    conversation_ids = list(entries.values_list('conversation_id', flat=True))
    entries.delete()
    for conversation in Conversation.objects.filter(pk__in=conversation_ids):
        if conversation.entries.exclude(kind=HubEntry.Kind.NOTE).exists():
            refresh_activity(conversation)
        else:
            conversation.delete()
    ConversationLink.objects.filter(
        target_content_type=ContentType.objects.get_for_model(model),
        target_object_id=object_id,
    ).delete()
