"""Signed email-verification links (24h) and the actions unlocked by them."""

import logging
from smtplib import SMTPException

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction

logger = logging.getLogger(__name__)

SALT = 'paknomik.email-verification'
GENERIC_RESEND_MESSAGE = (
    "Si un compte non vérifié correspond à cette adresse e-mail, un nouveau lien "
    "de vérification vient d'être envoyé."
)
INVALID_LINK_MESSAGE = "Ce lien de vérification est invalide ou a expiré."
NOT_VERIFIED_MESSAGE = "Vérifiez votre adresse e-mail avant de vous connecter."


def make_token(user) -> str:
    return signing.dumps({'uid': user.pk, 'email': user.email}, salt=SALT)


def resolve_user(token: str):
    """Return the user matching a valid, unexpired token, else None."""
    max_age = int(getattr(settings, 'EMAIL_VERIFICATION_TIMEOUT', 86400) or 86400)
    try:
        data = signing.loads(token, salt=SALT, max_age=max_age)
    except signing.BadSignature:
        return None
    User = get_user_model()
    user = User.objects.filter(pk=data.get('uid'), email=data.get('email'), is_active=True).first()
    return user


def verification_link(token: str) -> str:
    base = (getattr(settings, 'FRONTEND_URL', '') or 'https://paknomik.com').rstrip('/')
    return f'{base}/verify-email/{token}'


def send_verification_email(user) -> bool:
    """Send the link from DEFAULT_FROM_EMAIL (no_reply@paknomik.com). False on failure."""
    link = verification_link(make_token(user))
    hours = max(1, int(getattr(settings, 'EMAIL_VERIFICATION_TIMEOUT', 86400) or 86400) // 3600)
    subject = 'Confirmez votre adresse e-mail Paknomik'
    text_body = (
        f'Bonjour,\n\nConfirmez votre adresse e-mail en ouvrant ce lien '
        f'(valable {hours} h) :\n{link}\n\n'
        "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message.\n"
    )
    html_body = (
        f'<p>Bonjour,</p><p>Confirmez votre adresse e-mail (lien valable {hours} h) :</p>'
        f'<p><a href="{link}">Confirmer mon e-mail</a></p>'
        "<p>Si vous n'êtes pas à l'origine de cette demande, ignorez ce message.</p>"
    )
    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'Paknomik <no_reply@paknomik.com>')
    message = EmailMultiAlternatives(subject, text_body, from_email, [user.email])
    message.attach_alternative(html_body, 'text/html')
    try:
        message.send(fail_silently=False)
    except (SMTPException, OSError) as exc:
        logger.error('verification_email_failed: %s %s', exc.__class__.__name__, str(exc)[:200])
        return False
    return True


@transaction.atomic
def mark_verified(user) -> None:
    """Set email_verified and release the grants held back at registration."""
    from buyer_space.wallet import grant_company_registration
    from user.events import log_buyer_event
    from user.models import Event, SupplierScore
    from user.scoring import handle_supplier_created

    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=['email_verified'])
    if user.supplier_id:
        if not SupplierScore.objects.filter(supplier_id=user.supplier_id).exists():
            handle_supplier_created(user.supplier, actor_user=user)
    elif not user.supplier_claim_pending:
        log_buyer_event(
            user,
            Event.EventType.BUYER_REGISTER,
            {'method': 'email', 'company_name': user.company_name or ''},
        )
        grant_company_registration(user)


@transaction.atomic
def approve_supplier_claim(user) -> bool:
    """Admin step: link the pending supplier. Requires a verified email."""
    from user.models import Supplier
    from user.scoring import award_profile_bonuses_for_supplier, ensure_supplier_score

    if not (user.supplier_claim_pending and user.email_verified):
        return False
    supplier = Supplier.objects.filter(email__iexact=user.email).first()
    if supplier is None:
        return False
    user.supplier = supplier
    user.supplier_claim_pending = False
    user.save(update_fields=['supplier', 'supplier_claim_pending'])
    ensure_supplier_score(supplier.id)
    award_profile_bonuses_for_supplier(supplier, actor_user=user)
    return True
