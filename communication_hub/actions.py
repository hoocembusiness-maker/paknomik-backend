"""What staff can change from the Hub. Source records are written through their models."""

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from buyer_space.models import ServiceRequest, ServiceRequestMessage
from communication_hub import ingest as hub
from communication_hub import mailbox, social, whatsapp
from communication_hub.models import Conversation, InternalNote
from communication_hub.sources import (
    contact_form,
    email_message,
    note,
    service_request,
    social_message,
    support,
    whatsapp_message,
)
from user import rbac
from user.contact_models import ContactMessage
from user.models import SupportConversation, SupportMessage

User = get_user_model()

MAX_BODY = 3000


class NotSent(APIException):
    """An outside service did not take the reply."""

    status_code = 503


def can_be_assigned(user) -> bool:
    return user.is_active and user.is_staff and rbac.has_permission(user, rbac.COMMUNICATIONS_READ)


def assignees():
    staff = User.objects.filter(is_staff=True, is_active=True).order_by('first_name', 'email')
    return [user for user in staff if can_be_assigned(user)]


def clean_body(value) -> str:
    body = str(value or '').strip()
    if not body or len(body) > MAX_BODY:
        raise ValidationError({'error': f'Message requis ({MAX_BODY} caractères maximum).'})
    return body


def _source_id(conversation) -> int:
    return int(conversation.thread_key.rsplit(':', 1)[1])


def _set_status(conversation, user, value):
    if value not in conversation.allowed_statuses:
        raise ValidationError(
            {'error': 'Ce statut ne peut pas être choisi pour cette conversation.'}
        )
    closed = value == Conversation.Status.CLOSED
    if conversation.source_type == Conversation.Source.SUPPORT:
        # Same right as closing the thread from the support screen.
        rbac.require_permission(user, rbac.SUPPORT_MANAGE)
        thread = SupportConversation.objects.get(pk=_source_id(conversation))
        thread.status = (
            SupportConversation.Status.CLOSED if closed else SupportConversation.Status.OPEN
        )
        thread.save(update_fields=['status', 'updated_at'])
        support.ingest(thread)
    elif conversation.source_type == Conversation.Source.CONTACT_FORM:
        rbac.require_permission(user, rbac.SUPPORT_MANAGE)
        message = ContactMessage.objects.get(pk=_source_id(conversation))
        message.status = ContactMessage.Status.HANDLED if closed else ContactMessage.Status.NEW
        message.save(update_fields=['status'])
        contact_form.ingest(message)
    conversation.refresh_from_db()
    hub.update_conversation(conversation, status=value)


def _assignee(value):
    if value is None:
        return None
    user = User.objects.filter(pk=value).first() if isinstance(value, int) else None
    if user is None or not can_be_assigned(user):
        raise ValidationError({'error': 'Cette personne ne peut pas recevoir de conversation.'})
    return user


@transaction.atomic
def update_conversation(conversation, user, data, *, request=None):
    """Apply `status`, `priority` and `assignedTo`. Keys that are absent stay unchanged."""

    def snapshot():
        return {
            'status': conversation.status,
            'priority': conversation.priority,
            'assignedTo': conversation.assigned_to_id,
        }

    before = snapshot()
    if 'assignedTo' in data:
        hub.update_conversation(conversation, assigned_to=_assignee(data['assignedTo']))
    if 'priority' in data:
        if data['priority'] not in Conversation.Priority.values:
            raise ValidationError({'error': 'Priorité invalide.'})
        hub.update_conversation(conversation, priority=data['priority'])
    if 'status' in data and data['status'] != conversation.status:
        _set_status(conversation, user, data['status'])
    after = snapshot()
    if after != before:
        rbac.log_audit(
            user,
            'communications.update',
            entity_type='HubConversation',
            entity_id=conversation.pk,
            old_value=before,
            new_value=after,
            request=request,
        )


@transaction.atomic
def add_note(conversation, user, body) -> InternalNote:
    created = InternalNote.objects.create(
        conversation=conversation, author=user, body=clean_body(body)
    )
    # Indexed here as well as by the signal, so the response already includes it.
    note.ingest(created)
    return created


@transaction.atomic
def reply(conversation, user, body, upload=None):
    """Answer the contact: through the channel they wrote on."""
    if upload is None:
        body = clean_body(body)
    else:
        if conversation.source_type != Conversation.Source.WHATSAPP:
            raise ValidationError({'error': 'Les fichiers ne sont pas encore pris en charge ici.'})
        # A file can go without text.
        body = clean_body(body) if str(body or '').strip() else ''
    if conversation.source_type == Conversation.Source.EMAIL:
        try:
            sent = mailbox.send_reply(conversation.thread_key, body, user)
        except mailbox.MailboxError as error:
            raise NotSent({'error': str(error)}) from error
        email_message.ingest(sent)
    elif conversation.source_type == Conversation.Source.WHATSAPP:
        number = conversation.thread_key.split(':', 1)[1]
        try:
            sent = whatsapp.send_reply(number, body, user, upload)
        except whatsapp.WhatsAppError as error:
            raise NotSent({'error': str(error)}) from error
        whatsapp_message.ingest(sent)
    elif conversation.source_type in social.NETWORKS:
        network = social.NETWORKS[conversation.source_type]
        contact_id = conversation.thread_key.split(':', 1)[1]
        try:
            sent = social.send_reply(network, contact_id, body, user)
        except social.SocialError as error:
            raise NotSent({'error': str(error)}) from error
        social_message.ingest(sent)
    elif conversation.source_type == Conversation.Source.SUPPORT:
        rbac.require_permission(user, rbac.SUPPORT_MANAGE)
        thread = SupportConversation.objects.get(pk=_source_id(conversation))
        message = SupportMessage.objects.create(
            conversation=thread, sender=user, content=body, is_staff_reply=True
        )
        thread.status = SupportConversation.Status.OPEN
        thread.save(update_fields=['status', 'updated_at'])
        support.ingest(message)
    elif conversation.source_type == Conversation.Source.SERVICE_REQUEST:
        source = ServiceRequest.objects.get(pk=_source_id(conversation))
        if source.requested_by_id == user.pk:
            raise PermissionDenied(
                {'error': 'Vous êtes à l’origine de cette demande.', 'code': 'own_request'}
            )
        message = ServiceRequestMessage.objects.create(
            request=source, author=user, role=ServiceRequestMessage.Role.TEAM, body=body
        )
        service_request.ingest(message)
    else:
        raise ValidationError({'error': 'On ne peut pas répondre à cette conversation.'})
