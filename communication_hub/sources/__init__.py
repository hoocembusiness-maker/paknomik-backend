"""One adapter per internal source.

An adapter exposes:
  ENTRY_MODELS  models that produce timeline entries
  STATUS_MODELS models whose status changes are mirrored on the conversation
  ingest(obj)   index one row of any of those models
  text(obj)     full text of an entry source
  backfill()    rows to index, oldest first
"""

from communication_hub.sources import (
    contact_form,
    direct_message,
    email_message,
    follow,
    note,
    order,
    pakmedia_question,
    pakmedia_thread,
    quote,
    rfq,
    service_request,
    social_message,
    support,
    whatsapp_message,
)

ADAPTERS = (
    support,
    contact_form,
    direct_message,
    service_request,
    rfq,
    quote,
    order,
    pakmedia_thread,
    pakmedia_question,
    follow,
    email_message,
    whatsapp_message,
    social_message,
    note,
)


def adapter_for(model):
    for adapter in ADAPTERS:
        if model in adapter.ENTRY_MODELS or model in adapter.STATUS_MODELS:
            return adapter
    return None
