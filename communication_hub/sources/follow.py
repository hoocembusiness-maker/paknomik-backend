"""A buyer following a supplier or adding one of its products to favorites."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from user.models import BuyerFavoriteProduct, BuyerFavoriteSupplier

ENTRY_MODELS = (BuyerFavoriteSupplier, BuyerFavoriteProduct)
STATUS_MODELS = ()


@transaction.atomic
def ingest(obj):
    supplier = obj.supplier if isinstance(obj, BuyerFavoriteSupplier) else obj.product.supplier
    conversation = hub.upsert_conversation(
        f'follow:{supplier.pk}:{obj.buyer_id}',
        source_type=Conversation.Source.FOLLOW,
        supplier=supplier,
        contact_user=obj.buyer,
        contact_label=hub.user_label(obj.buyer),
        subject=f'Intérêt pour {supplier.company_name}'[:255],
    )
    hub.add_entry(
        conversation,
        obj,
        kind=HubEntry.Kind.ACTIVITY,
        direction=HubEntry.Direction.INBOUND,
        author=obj.buyer,
        text=text(obj),
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, BuyerFavoriteSupplier):
        return 'Suit ce fournisseur'
    return f'A ajouté le produit « {obj.product.name} » aux favoris'


def backfill():
    yield from BuyerFavoriteSupplier.objects.select_related('buyer', 'supplier').order_by('id')
    yield from BuyerFavoriteProduct.objects.select_related(
        'buyer', 'product__supplier'
    ).order_by('id')
