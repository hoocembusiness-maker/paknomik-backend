"""The supplier inbox: indexing, visibility, timeline, replies, notes, assignment, alerts.

Every function takes the supplier it works for: nothing here reads across suppliers.
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from crm import notifications
from crm.access import member_for, visible
from crm.models import (
    AssignmentChange,
    ChannelMessage,
    Conversation,
    InternalNote,
    Notification,
    Role,
    SupplierMember,
)
from user import rbac
from user.models import CrmContact, Message, Opportunity, RFQRequest, RFQRequestEvent, User

logger = logging.getLogger(__name__)

Kind = Conversation.Kind
Status = Conversation.Status

UNANSWERED_AFTER = timedelta(hours=24)


def person_name(user) -> str:
    if user is None:
        return ''
    return f'{user.first_name} {user.last_name}'.strip() or user.username


def buyer_label(buyer) -> str:
    """A name to show. Never the e-mail address: that one may be masked."""
    if buyer is None:
        return 'Client'
    return (
        (buyer.company_name or '').strip()
        or f'{buyer.first_name} {buyer.last_name}'.strip()
        or f'Acheteur #{buyer.pk}'
    )


# ── Who may see what ────────────────────────────────────────────────────────


def conversations_for(member):
    """A manager sees every conversation of the supplier, a representative their own."""
    return visible(Conversation.objects.all(), member, owner_field='assigned_to')


def get_conversation(member, pk) -> Conversation:
    """A conversation outside the member's reach does not exist for them."""
    conversation = conversations_for(member).select_related('buyer', 'rfq', 'assigned_to').filter(pk=pk).first()
    if conversation is None:
        from rest_framework.exceptions import NotFound

        raise NotFound()
    return conversation


def team_users(supplier):
    """Accounts that can work in this supplier's inbox: managers and active representatives."""
    manager_ids = set(
        User.objects.filter(supplier=supplier, is_active=True).values_list('pk', flat=True)
    )
    manager_ids |= set(
        SupplierMember.objects.filter(
            supplier=supplier, role=Role.MANAGER, status=SupplierMember.Status.ACTIVE
        ).values_list('user_id', flat=True)
    )
    rep_ids = set(
        SupplierMember.objects.filter(
            supplier=supplier, role=Role.COMMERCIAL, status=SupplierMember.Status.ACTIVE
        ).values_list('user_id', flat=True)
    )
    return User.objects.filter(pk__in=manager_ids | rep_ids, is_active=True), manager_ids


def recipients_for(conversation):
    """The person in charge, or every manager while nobody is."""
    users, manager_ids = team_users(conversation.supplier)
    if conversation.assigned_to_id:
        assignee = users.filter(pk=conversation.assigned_to_id).first()
        if assignee:
            return [assignee]
    return list(users.filter(pk__in=manager_ids))


# ── Indexing what Paknomik already stores ───────────────────────────────────


def _reopen_on_inbound(conversation, previous_inbound):
    if (
        conversation.last_inbound_at
        and conversation.last_inbound_at != previous_inbound
        and conversation.status in (Status.RESOLVED, Status.ARCHIVED)
    ):
        conversation.status = Status.OPEN


def refresh_direct(conversation) -> Conversation:
    rows = Message.objects.filter(
        supplier_id=conversation.supplier_id, buyer_id=conversation.buyer_id
    ).aggregate(last=Max('created_at'), inbound=Max('created_at', filter=Q(sender_id=F('buyer_id'))))
    previous_inbound = conversation.last_inbound_at
    if rows['last']:
        conversation.last_message_at = rows['last']
    conversation.last_inbound_at = rows['inbound']
    _reopen_on_inbound(conversation, previous_inbound)
    conversation.save()
    return conversation


def ensure_direct(supplier, buyer_id) -> tuple[Conversation, bool]:
    return Conversation.objects.get_or_create(
        supplier=supplier,
        source_key=f'direct:{buyer_id}',
        defaults={'kind': Kind.DIRECT, 'buyer_id': buyer_id},
    )


def ensure_rfq(rfq) -> tuple[Conversation, bool]:
    return Conversation.objects.get_or_create(
        supplier_id=rfq.supplier_id,
        source_key=f'rfq:{rfq.pk}',
        defaults={
            'kind': Kind.RFQ,
            'buyer_id': rfq.buyer_id,
            'rfq': rfq,
            'last_message_at': rfq.created_at,
            'last_inbound_at': rfq.created_at,
        },
    )


def message_saved(message) -> None:
    """A buyer message or a reply was stored: keep the index and alert the team."""
    conversation, _ = ensure_direct(message.supplier, message.buyer_id)
    refresh_direct(conversation)
    if message.sender_id == message.buyer_id:
        notify(
            conversation,
            Notification.Kind.NEW_MESSAGE,
            f'Nouveau message de {buyer_label(message.buyer)}',
        )


def rfq_saved(rfq, created) -> None:
    conversation, made = ensure_rfq(rfq)
    if made and created:
        notify(
            conversation,
            Notification.Kind.NEW_RFQ,
            f'Nouvelle demande de devis de {rfq.name or buyer_label(rfq.buyer)}',
        )


@transaction.atomic
def sync_supplier(supplier) -> None:
    """Bring the index up to date for one supplier, without sending any alert."""
    known = {
        c.source_key: c
        for c in Conversation.objects.filter(supplier=supplier, kind=Kind.DIRECT)
    }
    rows = (
        Message.objects.filter(supplier=supplier)
        .values('buyer_id')
        .annotate(last=Max('created_at'), inbound=Max('created_at', filter=Q(sender_id=F('buyer_id'))))
    )
    for row in rows:
        key = f'direct:{row["buyer_id"]}'
        conversation = known.get(key)
        if conversation is None:
            Conversation.objects.create(
                supplier=supplier,
                kind=Kind.DIRECT,
                source_key=key,
                buyer_id=row['buyer_id'],
                last_message_at=row['last'],
                last_inbound_at=row['inbound'],
            )
        elif conversation.last_message_at != row['last'] or conversation.last_inbound_at != row['inbound']:
            previous = conversation.last_inbound_at
            conversation.last_message_at = row['last']
            conversation.last_inbound_at = row['inbound']
            _reopen_on_inbound(conversation, previous)
            conversation.save()

    have = set(
        Conversation.objects.filter(supplier=supplier, kind=Kind.RFQ).values_list('rfq_id', flat=True)
    )
    for rfq in RFQRequest.objects.filter(supplier=supplier).exclude(pk__in=have):
        ensure_rfq(rfq)


# ── Alerts ──────────────────────────────────────────────────────────────────


def notify(
    conversation, kind, text, recipients=None, exclude=None, supplier=None
) -> list[Notification]:
    recipients = recipients if recipients is not None else recipients_for(conversation)
    supplier_id = conversation.supplier_id if conversation else supplier.pk
    created = []
    for user in recipients:
        if exclude is not None and user.pk == exclude.pk:
            continue
        created.append(
            Notification.objects.create(
                supplier_id=supplier_id,
                recipient=user,
                kind=kind,
                conversation=conversation,
                text=text[:255],
            )
        )
    notifications.deliver(created)
    return created


def notify_unanswered(now=None) -> int:
    """Alert the person in charge of customers who have waited too long.

    Meant to run from a schedule. One alert per conversation per day.
    """
    now = now or timezone.now()
    cutoff = now - UNANSWERED_AFTER
    waiting = Conversation.objects.filter(
        status__in=(Status.OPEN, Status.PENDING),
        last_inbound_at__isnull=False,
        last_inbound_at__lte=cutoff,
        last_message_at=F('last_inbound_at'),
    ).filter(Q(last_reminded_at__isnull=True) | Q(last_reminded_at__lte=now - timedelta(days=1)))
    sent = 0
    for conversation in waiting.select_related('supplier', 'buyer'):
        notify(
            conversation,
            Notification.Kind.UNANSWERED,
            f'{customer_name(conversation)} attend une réponse depuis plus de 24 heures',
        )
        conversation.last_reminded_at = now
        conversation.save(update_fields=['last_reminded_at', 'updated_at'])
        sent += 1
    return sent


# ── Reading ─────────────────────────────────────────────────────────────────


def unread_counts(conversations) -> dict[int, int]:
    direct = [c for c in conversations if c.kind == Kind.DIRECT]
    counts = {c.pk: 0 for c in conversations}
    if direct:
        by_buyer = {
            row['buyer_id']: row['n']
            for row in Message.objects.filter(
                supplier_id=direct[0].supplier_id,
                read_by_supplier=False,
                sender_id=F('buyer_id'),
                buyer_id__in=[c.buyer_id for c in direct],
            )
            .values('buyer_id')
            .annotate(n=Count('id'))
        }
        for c in direct:
            counts[c.pk] = by_buyer.get(c.buyer_id, 0)
    for c in conversations:
        if c.kind == Kind.RFQ and c.seen_at is None:
            counts[c.pk] = 1
    mails = [c.pk for c in conversations if c.kind == Kind.EMAIL]
    if mails:
        for row in (
            ChannelMessage.objects.filter(
                conversation_id__in=mails, direction=ChannelMessage.Direction.IN, is_read=False
            )
            .values('conversation_id')
            .annotate(n=Count('id'))
        ):
            counts[row['conversation_id']] = row['n']
    return counts


def mark_read(conversation, member) -> None:
    """Opening a conversation reads it, unless a manager is only looking over a colleague's."""
    supervising = (
        member.role == Role.MANAGER
        and conversation.assigned_to_id
        and conversation.assigned_to_id != member.user_id
    )
    if supervising:
        return
    now = timezone.now()
    if conversation.kind == Kind.DIRECT:
        Message.objects.filter(
            supplier_id=conversation.supplier_id,
            buyer_id=conversation.buyer_id,
            read_by_supplier=False,
        ).exclude(sender_id=member.user_id).update(read_by_supplier=True, read_by_supplier_at=now)
    elif conversation.kind == Kind.EMAIL:
        conversation.channel_messages.filter(is_read=False).update(is_read=True)
    elif conversation.seen_at is None:
        conversation.seen_at = now
        conversation.save(update_fields=['seen_at', 'updated_at'])


def title_of(conversation) -> str:
    if conversation.kind == Kind.EMAIL:
        return conversation.subject or '(sans objet)'
    if conversation.kind == Kind.RFQ and conversation.rfq_id:
        rfq = conversation.rfq
        return (rfq.title or '').strip() or f'Demande de devis #{rfq.pk}'
    return buyer_label(conversation.buyer)


def customer_name(conversation) -> str:
    if conversation.kind == Kind.EMAIL:
        return conversation.contact_name or conversation.contact_address or 'Client'
    if conversation.buyer_id:
        return buyer_label(conversation.buyer)
    if conversation.rfq_id:
        return conversation.rfq.name or 'Client'
    return 'Client'


def last_preview(conversation) -> str:
    if conversation.kind == Kind.EMAIL:
        last = conversation.channel_messages.order_by('-sent_at').first()
        return (last.body if last else '')[:140]
    if conversation.kind == Kind.DIRECT:
        last = (
            Message.objects.filter(
                supplier_id=conversation.supplier_id, buyer_id=conversation.buyer_id
            )
            .order_by('-created_at')
            .first()
        )
        return (last.content if last else '')[:140]
    rfq = conversation.rfq
    return ((rfq.message if rfq else '') or '')[:140]


def _rfq_text(rfq) -> str:
    lines = []
    if rfq.product_id:
        lines.append(f'Produit : {rfq.product.name}')
    if rfq.quantity_estimate:
        lines.append(f'Quantité : {rfq.quantity_estimate} {rfq.quantity_unit}'.strip())
    if rfq.destination:
        lines.append(f'Destination : {rfq.destination}')
    if rfq.message:
        lines.append('')
        lines.append(rfq.message)
    return '\n'.join(lines).strip() or 'Demande de devis'


def timeline(conversation, viewer) -> list[dict]:
    entries = []
    if conversation.kind == Kind.DIRECT:
        messages = Message.objects.filter(
            supplier_id=conversation.supplier_id, buyer_id=conversation.buyer_id
        ).select_related('sender')
        for m in messages:
            inbound = m.sender_id == m.buyer_id
            entries.append(
                {
                    'id': f'm{m.pk}',
                    'type': 'message',
                    'direction': 'inbound' if inbound else 'outbound',
                    'author': buyer_label(m.sender) if inbound else person_name(m.sender),
                    'body': m.content,
                    'at': m.created_at,
                    # Only what Paknomik really records: the buyer opening the message.
                    'deliveryStatus': None if inbound else ('read' if m.read_by_buyer else 'sent'),
                }
            )
    elif conversation.kind == Kind.EMAIL:
        for m in conversation.channel_messages.select_related('sent_by').prefetch_related('attachments'):
            inbound = m.direction == ChannelMessage.Direction.IN
            entries.append(
                {
                    'id': f'c{m.pk}',
                    'type': 'message',
                    'direction': 'inbound' if inbound else 'outbound',
                    'author': (m.from_name or m.from_address) if inbound else person_name(m.sent_by),
                    'body': m.body,
                    'at': m.sent_at,
                    # An accepted hand-over to the mail server, not a delivery receipt.
                    'deliveryStatus': None if inbound else 'sent',
                    'attachments': [
                        {
                            'id': a.pk,
                            'name': a.filename,
                            'type': a.content_type,
                            'size': a.size,
                        }
                        for a in m.attachments.all()
                    ],
                }
            )
    elif conversation.rfq_id:
        rfq = conversation.rfq
        entries.append(
            {
                'id': f'r{rfq.pk}',
                'type': 'message',
                'direction': 'inbound',
                'author': rfq.name or customer_name(conversation),
                'body': _rfq_text(rfq),
                'at': rfq.created_at,
                'deliveryStatus': None,
            }
        )
        for event in RFQRequestEvent.objects.filter(rfq=rfq).exclude(
            action=RFQRequestEvent.Action.SUBMITTED
        ).select_related('actor'):
            entries.append(
                {
                    'id': f'e{event.pk}',
                    'type': 'activity',
                    'text': ' — '.join(
                        part for part in (event.get_action_display(), event.comment) if part
                    ),
                    'at': event.created_at,
                }
            )
    for note in conversation.notes.select_related('author').prefetch_related('mentions'):
        entries.append(
            {
                'id': f'n{note.pk}',
                'type': 'note',
                'author': person_name(note.author),
                'body': note.body,
                'mentions': [person_name(u) for u in note.mentions.all()],
                'at': note.created_at,
            }
        )
    for change in conversation.assignments.select_related('from_user', 'to_user', 'changed_by'):
        if change.to_user_id:
            text = f'Attribuée à {person_name(change.to_user)} par {person_name(change.changed_by)}'
        else:
            text = f'Attribution retirée par {person_name(change.changed_by)}'
        entries.append({'id': f'a{change.pk}', 'type': 'activity', 'text': text, 'at': change.created_at})
    entries.sort(key=lambda e: e['at'])
    return entries


def customer_card(conversation) -> dict:
    """What the sidebar shows, with the same masking as the CRM."""
    from user.crm import contact_payload

    card = {'name': customer_name(conversation), 'inCrm': False, 'contact': None, 'opportunities': []}
    if conversation.kind == Kind.EMAIL:
        # The address is the one this person wrote from, to this supplier's own mailbox.
        card['name'] = customer_name(conversation)
        card['requestContact'] = {
            'name': conversation.contact_name,
            'company': '',
            'email': conversation.contact_address,
            'phone': '',
        }
        known = CrmContact.objects.filter(
            supplier_id=conversation.supplier_id,
            email__iexact=conversation.contact_address,
            is_archived=False,
        ).first()
        if known:
            card['inCrm'] = True
    if conversation.buyer_id:
        contact = (
            CrmContact.objects.filter(
                supplier_id=conversation.supplier_id,
                user_id=conversation.buyer_id,
                is_archived=False,
            )
            .select_related('company', 'user', 'supplier')
            .first()
        )
        if contact:
            card['inCrm'] = True
            card['contact'] = contact_payload(contact)
            card['opportunities'] = [
                {'id': o.pk, 'title': o.title, 'stage': o.stage}
                for o in Opportunity.objects.filter(supplier_id=conversation.supplier_id, contact=contact)
                .order_by('-updated_at')[:5]
            ]
    if conversation.rfq_id:
        rfq = conversation.rfq
        # They typed these into this supplier's own quote request.
        card['requestContact'] = {
            'name': rfq.name,
            'company': rfq.company,
            'email': rfq.email,
            'phone': rfq.phone,
        }
    return card


# ── Acting ──────────────────────────────────────────────────────────────────


def can_reply(conversation) -> bool:
    if conversation.kind == Kind.EMAIL:
        account = conversation.channel_account
        return bool(account and account.status == 'connected')
    return conversation.kind == Kind.DIRECT and conversation.buyer_id is not None


@transaction.atomic
def send_reply(conversation, user, content):
    if conversation.kind == Kind.EMAIL:
        from crm.email_channel import send_email_reply

        return send_email_reply(conversation, user, content)
    if not can_reply(conversation):
        raise ValidationError(
            {'error': 'Répondez à cette demande depuis la page « Demandes de devis ».'}
        )
    message = Message.objects.create(
        supplier_id=conversation.supplier_id,
        buyer_id=conversation.buyer_id,
        sender=user,
        content=content,
        read_by_supplier=True,
        read_by_buyer=False,
    )
    try:
        from user.scoring import handle_supplier_message_reply

        handle_supplier_message_reply(
            conversation.supplier_id, conversation.buyer_id, message, actor_user=user
        )
    except Exception:
        logger.exception('Reply scoring failed for message %s', message.pk)
    if conversation.status in (Status.OPEN, Status.RESOLVED, Status.ARCHIVED):
        conversation.status = Status.PENDING
        conversation.save(update_fields=['status', 'updated_at'])
    return message


def _check_assignee(conversation, user_id) -> User | None:
    if user_id is None:
        return None
    users, _ = team_users(conversation.supplier)
    assignee = users.filter(pk=user_id).first()
    if assignee is None:
        raise ValidationError({'error': 'Ce membre ne fait pas partie de votre équipe.'})
    return assignee


@transaction.atomic
def assign(conversation, member, user_id, request=None) -> Conversation:
    if member.role != Role.MANAGER:
        raise PermissionDenied({'error': 'Réservé au responsable.', 'code': 'manager_only'})
    assignee = _check_assignee(conversation, user_id)
    previous = conversation.assigned_to
    if (previous.pk if previous else None) == (assignee.pk if assignee else None):
        return conversation
    conversation.assigned_to = assignee
    conversation.save(update_fields=['assigned_to', 'updated_at'])
    AssignmentChange.objects.create(
        conversation=conversation, from_user=previous, to_user=assignee, changed_by=member.user
    )
    rbac.log_audit(
        member.user,
        'inbox.assign',
        entity_type='crm.Conversation',
        entity_id=conversation.pk,
        old_value={'assignedTo': previous.pk if previous else None},
        new_value={'assignedTo': assignee.pk if assignee else None},
        request=request,
    )
    if assignee:
        notify(
            conversation,
            Notification.Kind.ASSIGNED,
            f'{title_of(conversation)} vous a été attribuée',
            recipients=[assignee],
            exclude=member.user,
        )
    return conversation


def update_fields(conversation, status=None, priority=None) -> Conversation:
    changed = []
    if status is not None:
        if status not in Status.values:
            raise ValidationError({'error': 'Statut inconnu.'})
        conversation.status = status
        changed.append('status')
    if priority is not None:
        if priority not in Conversation.Priority.values:
            raise ValidationError({'error': 'Priorité inconnue.'})
        conversation.priority = priority
        changed.append('priority')
    if changed:
        conversation.save(update_fields=[*changed, 'updated_at'])
    return conversation


@transaction.atomic
def add_note(conversation, user, body, mention_ids) -> InternalNote:
    body = (body or '').strip()
    if not body:
        raise ValidationError({'error': 'La note ne peut pas être vide.'})
    if len(body) > 5000:
        raise ValidationError({'error': 'La note est trop longue.'})
    users, manager_ids = team_users(conversation.supplier)
    # Only people who can open the conversation: the managers and the person in charge.
    reachable = set(manager_ids)
    if conversation.assigned_to_id:
        reachable.add(conversation.assigned_to_id)
    wanted = set(mention_ids or [])
    mentioned = list(users.filter(pk__in=wanted & reachable))
    if len(mentioned) != len(wanted):
        raise ValidationError(
            {'error': 'Une personne mentionnée ne peut pas ouvrir cette conversation.'}
        )
    note = InternalNote.objects.create(conversation=conversation, author=user, body=body)
    note.mentions.set(mentioned)
    for person in mentioned:
        notify(
            conversation,
            Notification.Kind.MENTION,
            f'{person_name(user)} vous a mentionné·e dans {title_of(conversation)}',
            recipients=[person],
            exclude=user,
        )
    return note


def team_payload(supplier) -> list[dict]:
    users, manager_ids = team_users(supplier)
    return [
        {
            'id': u.pk,
            'name': person_name(u),
            'role': Role.MANAGER if u.pk in manager_ids else Role.COMMERCIAL,
        }
        for u in users.order_by('first_name', 'username')
    ]
