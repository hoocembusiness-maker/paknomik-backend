"""Marketplace quote demands and what happens to their proposals."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import QuoteDemand, QuoteProposalEvent

ENTRY_MODELS = (QuoteDemand, QuoteProposalEvent)
STATUS_MODELS = ()


def _conversation_for(demand):
    conversation = hub.upsert_conversation(
        f'demand:{demand.pk}',
        source_type=Conversation.Source.QUOTE,
        contact_user=demand.buyer,
        contact_label=hub.user_label(demand.buyer),
        subject=f'Devis marché #{demand.pk}',
        status=(
            Conversation.Status.OPEN
            if demand.status == QuoteDemand.Status.OPEN
            else Conversation.Status.CLOSED
        ),
    )
    hub.add_link(conversation, demand, label=f'Devis #{demand.pk}')
    hub.add_entry(
        conversation,
        demand,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND,
        author=demand.buyer,
        text=text(demand),
        occurred_at=demand.created_at,
    )
    return conversation


@transaction.atomic
def ingest(obj):
    if isinstance(obj, QuoteDemand):
        _conversation_for(obj)
        return
    # A draft has not been shown to anyone.
    if obj.action == QuoteProposalEvent.Action.DRAFT_SAVED:
        return
    demand = obj.proposal.demand
    from_buyer = obj.actor_id == demand.buyer_id
    hub.add_entry(
        _conversation_for(demand),
        obj,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND if from_buyer else HubEntry.Direction.OUTBOUND,
        author=obj.actor,
        text=text(obj),
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, QuoteDemand):
        return f'Demande de devis publiée — quantité {obj.quantity}'
    return f'Proposition de {obj.proposal.supplier.company_name} : {obj.get_action_display()}'


def backfill():
    yield from QuoteDemand.objects.select_related('buyer').order_by('id')
    yield from QuoteProposalEvent.objects.select_related(
        'proposal__demand__buyer', 'proposal__supplier', 'actor'
    ).order_by('id')
