"""Alert e-mails for the inbox.

The e-mail never carries the customer's words or contact details: only how many
alerts are waiting, of which kind, and a link into the inbox (where the person must
be signed in). Alerts that arrive in a burst are grouped into one e-mail.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from crm.models import Notification, SupplierMember

logger = logging.getLogger(__name__)

#: Alert kinds that may go out by e-mail.
EMAIL_KINDS = (
    Notification.Kind.NEW_MESSAGE,
    Notification.Kind.NEW_RFQ,
    Notification.Kind.ASSIGNED,
    Notification.Kind.UNANSWERED,
)
#: Minimum time between two alert e-mails to the same person.
MIN_GAP = timedelta(minutes=10)
#: Older alerts are not e-mailed (e.g. right after someone turns the option on).
MAX_AGE = timedelta(hours=2)
MAX_LINKS = 5

_LABEL = {
    Notification.Kind.NEW_MESSAGE: 'nouveau(x) message(s)',
    Notification.Kind.NEW_RFQ: 'nouvelle(s) demande(s) de devis',
    Notification.Kind.ASSIGNED: 'conversation(s) qui vous ont été attribuées',
    Notification.Kind.UNANSWERED: 'conversation(s) en attente de réponse',
}


def can_receive(member, kind) -> bool:
    """May this person receive this kind of alert by e-mail?

    Extension point. The subscription grid is not decided yet: everyone may, for now.
    """
    return True


def _base() -> str:
    return (settings.FRONTEND_URL or 'https://paknomik.com').rstrip('/')


def _send_for(member, now) -> int:
    """Send one grouped e-mail with this person's waiting alerts. Returns how many."""
    pending = list(
        Notification.objects.filter(
            recipient=member.user,
            supplier=member.supplier,
            kind__in=EMAIL_KINDS,
            emailed_at__isnull=True,
            read_at__isnull=True,
            created_at__gte=now - MAX_AGE,
        ).order_by('created_at', 'id')
    )
    pending = [n for n in pending if can_receive(member, n.kind)]
    if not pending or not member.user.email:
        return 0

    counts = {}
    conversations = []
    for n in pending:
        counts[n.kind] = counts.get(n.kind, 0) + 1
        if n.conversation_id and n.conversation_id not in conversations:
            conversations.append(n.conversation_id)

    lines = [f'• {total} {_LABEL[kind]}' for kind, total in counts.items()]
    links = [f'{_base()}/supplier/inbox?c={pk}' for pk in conversations[:MAX_LINKS]]
    if len(conversations) > MAX_LINKS or not links:
        links.append(f'{_base()}/supplier/inbox')
    total = len(pending)
    body = (
        f'Bonjour,\n\nVous avez {total} nouvelle(s) alerte(s) dans la boîte de réception '
        f'de {member.supplier.company_name} sur Paknomik :\n\n'
        + '\n'.join(lines)
        + '\n\nOuvrez la conversation (connexion requise) :\n'
        + '\n'.join(links)
        + '\n\nPour ne plus recevoir ces e-mails, désactivez « Notification par email » '
        'en haut de la boîte de réception.'
    )
    subject = (
        'Nouveau message dans votre boîte de réception Paknomik'
        if total == 1
        else f'{total} nouvelles alertes dans votre boîte de réception Paknomik'
    )
    # Mark first: a failing mail server must never make us send the same alert twice.
    ids = [n.pk for n in pending]
    Notification.objects.filter(pk__in=ids).update(emailed_at=now)
    member.last_digest_at = now
    member.save(update_fields=['last_digest_at', 'updated_at'])
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [member.user.email])
    except Exception:
        logger.exception('Could not send the alert e-mail to member %s', member.pk)
        return 0
    return total


def _due(member, now) -> bool:
    return member.last_digest_at is None or member.last_digest_at <= now - MIN_GAP


def adapter(notifications) -> None:
    """Called for each new alert: send now unless an e-mail left a moment ago."""
    now = timezone.now()
    seen = set()
    for n in notifications:
        if n.kind not in EMAIL_KINDS or n.recipient_id in seen:
            continue
        seen.add(n.recipient_id)
        member = (
            SupplierMember.objects.filter(
                user_id=n.recipient_id,
                supplier_id=n.supplier_id,
                status=SupplierMember.Status.ACTIVE,
                notify_email=True,
            )
            .select_related('user', 'supplier')
            .first()
        )
        if member and can_receive(member, n.kind) and _due(member, now):
            _send_for(member, now)


def send_pending(now=None) -> int:
    """Send the grouped e-mail to everyone with waiting alerts. For the schedule."""
    now = now or timezone.now()
    waiting = (
        Notification.objects.filter(
            kind__in=EMAIL_KINDS,
            emailed_at__isnull=True,
            read_at__isnull=True,
            created_at__gte=now - MAX_AGE,
        )
        .values_list('recipient_id', 'supplier_id')
        .distinct()
    )
    sent = 0
    for user_id, supplier_id in waiting:
        member = (
            SupplierMember.objects.filter(
                user_id=user_id,
                supplier_id=supplier_id,
                status=SupplierMember.Status.ACTIVE,
                notify_email=True,
            )
            .select_related('user', 'supplier')
            .first()
        )
        if member and _due(member, now) and _send_for(member, now):
            sent += 1
    return sent
