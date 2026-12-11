"""Service requests: the request itself, then the messages exchanged with the team."""

from django.db import transaction

from buyer_space.models import ServiceRequest, ServiceRequestMessage
from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry

ENTRY_MODELS = (ServiceRequest, ServiceRequestMessage)
STATUS_MODELS = ()

ATTACHMENT_ONLY = 'Pièce jointe'

_STATUS = {
    ServiceRequest.Status.NEEDS_INFO: Conversation.Status.PENDING,
    ServiceRequest.Status.CLOSED: Conversation.Status.CLOSED,
}


def _conversation_for(request):
    conversation = hub.upsert_conversation(
        f'service:{request.pk}',
        source_type=Conversation.Source.SERVICE_REQUEST,
        contact_user=request.requested_by,
        contact_label=hub.user_label(request.requested_by),
        subject=request.title[:255],
        status=_STATUS.get(request.status, Conversation.Status.OPEN),
    )
    hub.add_link(conversation, request, label=request.reference or f'Demande #{request.pk}')
    # The opening entry keeps a request without any message visible in the inbox.
    hub.add_entry(
        conversation,
        request,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND,
        author=request.requested_by,
        text=text(request),
        occurred_at=request.created_at,
    )
    return conversation


@transaction.atomic
def ingest(obj):
    if isinstance(obj, ServiceRequest):
        _conversation_for(obj)
        return
    conversation = _conversation_for(obj.request)
    from_team = obj.role == ServiceRequestMessage.Role.TEAM
    hub.add_entry(
        conversation,
        obj,
        direction=HubEntry.Direction.OUTBOUND if from_team else HubEntry.Direction.INBOUND,
        author=obj.author,
        text=text(obj),
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, ServiceRequest):
        return obj.description or obj.title
    return obj.body or ATTACHMENT_ONLY


def backfill():
    yield from ServiceRequest.objects.select_related('requested_by').order_by('id')
    yield from ServiceRequestMessage.objects.select_related(
        'request__requested_by', 'author'
    ).order_by('id')
