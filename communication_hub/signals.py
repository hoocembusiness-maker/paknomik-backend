"""Keeps the index up to date without touching the views that write the sources.

Indexing runs after the source transaction commits, and a failure is logged rather
than raised: the Hub must never break a buyer's or supplier's request.
`manage.py hub_backfill` repairs anything that was missed.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save

logger = logging.getLogger(__name__)


def _run_safely(action, model, object_id):
    try:
        action()
    except Exception:
        logger.exception('Communication Hub indexing failed for %s #%s', model.__name__, object_id)


def source_saved(sender, instance, raw=False, **kwargs):
    if raw:
        return
    from communication_hub.sources import adapter_for

    object_id = instance.pk
    transaction.on_commit(
        lambda: _run_safely(lambda: adapter_for(sender).ingest(instance), sender, object_id)
    )


def source_deleted(sender, instance, **kwargs):
    from communication_hub.ingest import remove_source

    # Read now: Django clears the primary key once the delete is done.
    object_id = instance.pk
    transaction.on_commit(
        lambda: _run_safely(lambda: remove_source(sender, object_id), sender, object_id)
    )


def connect():
    from communication_hub.sources import ADAPTERS

    for adapter in ADAPTERS:
        for model in (*adapter.ENTRY_MODELS, *adapter.STATUS_MODELS):
            uid = f'communication_hub_{model._meta.label_lower}'
            post_save.connect(source_saved, sender=model, dispatch_uid=f'{uid}_saved')
        for model in adapter.ENTRY_MODELS:
            uid = f'communication_hub_{model._meta.label_lower}'
            post_delete.connect(source_deleted, sender=model, dispatch_uid=f'{uid}_deleted')
