"""JSON payloads (camelCase, like the rest of the API)."""

from communication_hub.ingest import user_label
from communication_hub.models import HubEntry


def person_payload(user):
    if user is None:
        return None
    return {'id': user.pk, 'name': user_label(user)}


def conversation_payload(conversation) -> dict:
    """Expects a row from `services.conversations_for`."""
    supplier = conversation.supplier
    return {
        'id': conversation.pk,
        'channel': conversation.channel,
        'source': conversation.source_type,
        'sourceLabel': conversation.get_source_type_display(),
        'subject': conversation.subject,
        'status': conversation.status,
        'priority': conversation.priority,
        'contact': {'userId': conversation.contact_user_id, 'name': conversation.contact_label},
        'supplier': {'id': supplier.pk, 'name': supplier.company_name} if supplier else None,
        'assignedTo': person_payload(conversation.assigned_to),
        'isPrivate': conversation.is_private,
        # Private text is only served by the timeline, where the read is audited.
        'preview': None if conversation.is_private else (conversation.latest_preview or ''),
        'unread': conversation.last_inbound_at is not None and not conversation.seen,
        'lastMessageAt': conversation.last_message_at,
        'createdAt': conversation.created_at,
    }


def link_payload(link) -> dict:
    return {
        'type': link.target_content_type.model,
        'id': link.target_object_id,
        'label': link.label,
    }


def entry_payload(entry, texts, files, *, restricted) -> dict:
    # Staff wrote the notes: they are never part of the private exchange.
    restricted = restricted and entry.kind != HubEntry.Kind.NOTE
    return {
        'id': entry.pk,
        'kind': entry.kind,
        'direction': entry.direction,
        'author': person_payload(entry.author),
        'body': None if restricted else texts.get(entry.pk, ''),
        'file': None if restricted else files.get(entry.pk),
        'restricted': restricted,
        'occurredAt': entry.occurred_at,
    }
