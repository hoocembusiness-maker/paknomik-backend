"""Inviting, accepting and disabling sales representatives."""

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from crm.access import member_for
from crm.models import Role, SupplierInvitation, SupplierMember
from user import rbac

logger = logging.getLogger(__name__)

LIFETIME = timedelta(days=7)
#: Keeps one account from sending unlimited mail in the supplier's name.
MAX_INVITATIONS_PER_DAY = 20
INVALID = 'Cette invitation n’est plus valable. Demandez-en une nouvelle au responsable.'


class MailNotSent(APIException):
    status_code = 503


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _link(token: str) -> str:
    base = (settings.FRONTEND_URL or 'https://paknomik.com').rstrip('/')
    # After "#": the browser never sends it to a server or writes it in its logs.
    return f'{base}/invitation#token={token}'


def invite(manager: SupplierMember, email, *, request=None) -> SupplierInvitation:
    email = str(email or '').strip().lower()
    try:
        validate_email(email)
    except DjangoValidationError:
        raise ValidationError({'error': 'Adresse e-mail invalide.'})
    supplier = manager.supplier
    if SupplierMember.objects.filter(
        supplier=supplier, user__email__iexact=email, status=SupplierMember.Status.ACTIVE
    ).exists() or supplier.users.filter(email__iexact=email).exists():
        raise ValidationError({'error': 'Cette personne fait déjà partie de l’équipe.'})
    since = timezone.now() - timedelta(days=1)
    if supplier.invitations.filter(created_at__gte=since).count() >= MAX_INVITATIONS_PER_DAY:
        raise ValidationError({'error': 'Trop d’invitations aujourd’hui. Réessayez demain.'})

    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        # Inviting again replaces the previous link.
        supplier.invitations.filter(
            email=email, accepted_at__isnull=True, revoked_at__isnull=True
        ).update(revoked_at=timezone.now())
        invitation = SupplierInvitation.objects.create(
            supplier=supplier,
            email=email,
            token_hash=_hash(token),
            invited_by=manager.user,
            expires_at=timezone.now() + LIFETIME,
        )
    try:
        send_mail(
            f'{supplier.company_name} vous invite sur Paknomik',
            (
                f'{supplier.company_name} vous invite à rejoindre son équipe commerciale '
                'sur Paknomik.\n\n'
                f'Connectez-vous ou créez un compte avec l’adresse {email}, puis acceptez :\n'
                f'{_link(token)}\n\n'
                f'Ce lien est valable {LIFETIME.days} jours.'
            ),
            settings.DEFAULT_FROM_EMAIL,
            [email],
        )
    except Exception as error:
        logger.exception('Could not send invitation %s', invitation.pk)
        invitation.revoked_at = timezone.now()
        invitation.save(update_fields=['revoked_at'])
        raise MailNotSent({'error': 'L’e-mail d’invitation n’a pas pu être envoyé.'}) from error
    rbac.log_audit(
        manager.user, 'crm.invite', entity_type='SupplierInvitation',
        entity_id=invitation.pk, request=request,
    )
    return invitation


def find(token) -> SupplierInvitation:
    invitation = (
        SupplierInvitation.objects.select_related('supplier')
        .filter(token_hash=_hash(str(token or '')))
        .first()
    )
    if invitation is None or not invitation.is_open:
        raise ValidationError({'error': INVALID, 'code': 'invalid_invitation'})
    return invitation


@transaction.atomic
def accept(user, token, *, request=None) -> SupplierMember:
    invitation = find(token)
    invitation = SupplierInvitation.objects.select_for_update().get(pk=invitation.pk)
    if not invitation.is_open:
        raise ValidationError({'error': INVALID, 'code': 'invalid_invitation'})
    if (user.email or '').strip().lower() != invitation.email:
        raise ValidationError(
            {'error': 'Connectez-vous avec l’adresse qui a reçu l’invitation.',
             'code': 'wrong_account'}
        )
    if user.is_staff or user.supplier_id:
        raise ValidationError(
            {'error': 'Ce compte ne peut pas devenir commercial.', 'code': 'not_eligible'}
        )
    current = member_for(user)
    if current and current.supplier_id != invitation.supplier_id:
        raise ValidationError(
            {'error': 'Ce compte appartient déjà à une autre équipe.', 'code': 'other_team'}
        )
    member, _ = SupplierMember.objects.update_or_create(
        user=user,
        defaults={
            'supplier': invitation.supplier,
            'role': Role.COMMERCIAL,
            'status': SupplierMember.Status.ACTIVE,
            'invited_by': invitation.invited_by,
        },
    )
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=['accepted_at'])
    rbac.log_audit(
        user, 'crm.invitation_accepted', entity_type='SupplierMember',
        entity_id=member.pk, request=request,
    )
    return member


def set_status(manager: SupplierMember, member: SupplierMember, value, *, request=None):
    if member.role != Role.COMMERCIAL:
        raise ValidationError(
            {'error': 'Un responsable se gère avec l’équipe Paknomik.'}
        )
    if value not in SupplierMember.Status.values:
        raise ValidationError({'error': 'Statut invalide.'})
    if value != member.status:
        previous, member.status = member.status, value
        member.save(update_fields=['status', 'updated_at'])
        rbac.log_audit(
            manager.user, 'crm.member_status', entity_type='SupplierMember',
            entity_id=member.pk, old_value={'status': previous},
            new_value={'status': value}, request=request,
        )
    return member
