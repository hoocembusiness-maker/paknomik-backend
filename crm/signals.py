"""Keep the inbox current without touching the views that write messages and quotes.

Runs after the source transaction commits. A failure is logged, never raised: a
buyer's message or quote request must never fail because of the inbox.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_save

logger = logging.getLogger(__name__)


def _later(action, label):
    def run():
        try:
            action()
        except Exception:
            logger.exception('Inbox indexing failed for %s', label)

    transaction.on_commit(run)


def message_saved(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    from crm import inbox

    _later(lambda: inbox.message_saved(instance), f'message {instance.pk}')


def rfq_saved(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    from crm import inbox

    _later(lambda: inbox.rfq_saved(instance, created), f'quote request {instance.pk}')


def connect():
    from user.models import Message, RFQRequest

    post_save.connect(message_saved, sender=Message, dispatch_uid='crm_inbox_message')
    post_save.connect(rfq_saved, sender=RFQRequest, dispatch_uid='crm_inbox_rfq')
