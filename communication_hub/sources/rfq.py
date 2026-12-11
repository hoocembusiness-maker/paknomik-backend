"""Storefront quote requests: the request, then its history.

Entries are short summaries. The free text between buyer and supplier is not copied.
"""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import RFQRequest, RFQRequestEvent

ENTRY_MODELS = (RFQRequest, RFQRequestEvent)
STATUS_MODELS = ()

_STATUS = {
    RFQRequest.Status.SUBMITTED: Conversation.Status.OPEN,
    RFQRequest.Status.IN_REVIEW: Conversation.Status.PENDING,
    RFQRequest.Status.QUOTED: Conversation.Status.PENDING,
}


def _conversation_for(rfq):
    conversation = hub.upsert_conversation(
        f'rfq:{rfq.pk}',
        source_type=Conversation.Source.RFQ,
        supplier=rfq.supplier,
        contact_user=rfq.buyer,
        contact_label=hub.user_label(rfq.buyer) or (rfq.company or rfq.name or rfq.email)[:255],
        subject=(rfq.title or f'Demande de devis #{rfq.pk}')[:255],
        status=_STATUS.get(rfq.status, Conversation.Status.CLOSED),
    )
    hub.add_link(conversation, rfq, label=f'Demande de devis #{rfq.pk}')
    hub.add_entry(
        conversation,
        rfq,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND,
        author=rfq.buyer,
        text=text(rfq),
        occurred_at=rfq.created_at,
    )
    return conversation


@transaction.atomic
def ingest(obj):
    if isinstance(obj, RFQRequest):
        _conversation_for(obj)
        return
    # The submission is already the opening entry.
    if obj.action == RFQRequestEvent.Action.SUBMITTED:
        return
    rfq = obj.rfq
    from_buyer = obj.actor_id is not None and obj.actor_id == rfq.buyer_id
    hub.add_entry(
        _conversation_for(rfq),
        obj,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND if from_buyer else HubEntry.Direction.OUTBOUND,
        author=obj.actor,
        text=text(obj),
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, RFQRequest):
        quantity = f' — quantité {obj.quantity_estimate}' if obj.quantity_estimate else ''
        return f'Demande de devis envoyée à {obj.supplier.company_name}{quantity}'
    return obj.get_action_display()


def backfill():
    yield from RFQRequest.objects.select_related('buyer', 'supplier').order_by('id')
    yield from RFQRequestEvent.objects.select_related(
        'rfq__buyer', 'rfq__supplier', 'actor'
    ).order_by('id')
