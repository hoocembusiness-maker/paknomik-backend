"""Inbox queries. Views only parse input and call these."""

from collections import defaultdict

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from communication_hub.models import Conversation, ConversationRead, HubEntry
from communication_hub.sources import adapter_for


def conversations_for(user):
    """All conversations, annotated with the unread flag of this staff member."""
    seen = ConversationRead.objects.filter(
        conversation=OuterRef('pk'),
        user=user,
        last_read_at__gte=OuterRef('last_inbound_at'),
    )
    latest = (
        HubEntry.objects.filter(conversation=OuterRef('pk'))
        .exclude(kind=HubEntry.Kind.NOTE)
        .order_by('-occurred_at', '-id')
    )
    return (
        Conversation.objects.select_related('contact_user', 'supplier', 'assigned_to')
        .annotate(seen=Exists(seen), latest_preview=Subquery(latest.values('preview')[:1]))
    )


def unread(queryset):
    return queryset.filter(last_inbound_at__isnull=False, seen=False)


def search(queryset, term):
    """Private message text is never searchable: a match would reveal its content."""
    text_match = HubEntry.objects.filter(
        conversation=OuterRef('pk'), preview__icontains=term
    ).exclude(conversation__source_type__in=Conversation.PRIVATE_SOURCES)
    return queryset.filter(
        Q(contact_label__icontains=term)
        | Q(subject__icontains=term)
        | Q(supplier__company_name__icontains=term)
        | Exists(text_match)
    )


def summary(user) -> dict:
    queryset = conversations_for(user)
    active = queryset.exclude(status=Conversation.Status.CLOSED)

    def counts(field, rows):
        return {
            row[field]: row['total']
            for row in rows.order_by().values(field).annotate(total=Count('id'))
        }

    return {
        'total': Conversation.objects.count(),
        'unread': unread(active).count(),
        'unassigned': active.filter(assigned_to__isnull=True).count(),
        'byStatus': counts('status', Conversation.objects.all()),
        'bySource': counts('source_type', Conversation.objects.all()),
    }


def mark_read(conversation, user):
    ConversationRead.objects.update_or_create(
        conversation=conversation, user=user, defaults={'last_read_at': timezone.now()}
    )


def entry_contents(entries) -> tuple[dict, dict]:
    """Full text and file of each entry, read from the source tables, one query per model."""
    by_type = defaultdict(list)
    for entry in entries:
        by_type[entry.source_content_type].append(entry)
    texts, files = {}, {}
    for content_type, group in by_type.items():
        model = content_type.model_class()
        adapter = adapter_for(model)
        if adapter is None:
            continue
        rows = model.objects.in_bulk([entry.source_object_id for entry in group])
        describe = getattr(adapter, 'file', None)
        for entry in group:
            row = rows.get(entry.source_object_id)
            if row is not None:
                texts[entry.pk] = adapter.text(row)
                if describe and (found := describe(row)):
                    files[entry.pk] = found
    return texts, files


def timeline(conversation):
    return (
        conversation.entries.select_related('author', 'source_content_type')
        .order_by(F('occurred_at').desc(), '-id')
    )
