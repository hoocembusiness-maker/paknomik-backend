"""Orders: creation, then status changes."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import Order, OrderStatusEvent

ENTRY_MODELS = (Order, OrderStatusEvent)
STATUS_MODELS = ()

_CLOSED = {
    Order.Status.COMPLETED,
    Order.Status.CANCELLED,
    Order.Status.EXPIRED,
    Order.Status.LOST,
}


def _status(order):
    if order.status == Order.Status.PENDING:
        return Conversation.Status.OPEN
    if order.status in _CLOSED:
        return Conversation.Status.CLOSED
    return Conversation.Status.PENDING


def _conversation_for(order):
    conversation = hub.upsert_conversation(
        f'order:{order.pk}',
        source_type=Conversation.Source.ORDER,
        supplier=order.supplier,
        contact_user=order.buyer,
        contact_label=hub.user_label(order.buyer) or order.guest_name[:255],
        subject=f'Commande #{order.pk} — {order.product.name}'[:255],
        status=_status(order),
    )
    hub.add_link(conversation, order, label=f'Commande #{order.pk}')
    hub.add_entry(
        conversation,
        order,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND,
        author=order.buyer,
        text=text(order),
        occurred_at=order.created_at,
    )
    return conversation


@transaction.atomic
def ingest(obj):
    if isinstance(obj, Order):
        _conversation_for(obj)
        return
    # An event without a previous status is the creation, already indexed.
    if not obj.from_status:
        return
    order = obj.order
    from_buyer = obj.actor_id is not None and obj.actor_id == order.buyer_id
    hub.add_entry(
        _conversation_for(order),
        obj,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND if from_buyer else HubEntry.Direction.OUTBOUND,
        author=obj.actor,
        text=text(obj),
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, Order):
        return f'Commande passée — {obj.quantity} u. · {obj.product.name}'
    labels = dict(Order.Status.choices)
    before = labels.get(obj.from_status, obj.from_status)
    after = labels.get(obj.to_status, obj.to_status)
    return f'Statut de la commande : {before} → {after}'


def backfill():
    yield from Order.objects.select_related('buyer', 'supplier', 'product').order_by('id')
    yield from OrderStatusEvent.objects.select_related(
        'order__buyer', 'order__supplier', 'order__product', 'actor'
    ).order_by('id')
