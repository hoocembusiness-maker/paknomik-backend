"""Where an alert goes once it is stored.

The in-app notification is the stored row itself. Other channels (e-mail, push, chat)
plug in here with `register`: each adapter gets the list of new `Notification` rows.
A failing adapter never blocks the others, nor the action that raised the alert.
"""

import logging

logger = logging.getLogger(__name__)

_adapters = []


def register(adapter) -> None:
    if adapter not in _adapters:
        _adapters.append(adapter)


def deliver(notifications) -> None:
    if not notifications:
        return
    for adapter in list(_adapters):
        try:
            adapter(notifications)
        except Exception:
            logger.exception('Notification adapter %r failed', adapter)
