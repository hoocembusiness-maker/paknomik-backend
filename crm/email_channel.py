"""E-mail channel (lot B): a supplier's own mailbox over IMAP (read) and SMTP (send).

Nothing here pretends: no password, no connection, no "connected". The network edges
are `fetch_new` (IMAP) and `smtp_send` (SMTP): tests replace them with fakes.
"""

import imaplib
import ipaddress
import logging
import re
import smtplib
import socket
import ssl
from datetime import datetime, timedelta, timezone as dt_timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.html import strip_tags
from rest_framework.exceptions import ValidationError

from crm import email_providers, inbox
from crm.email_hosts import check_host
from crm.models import ChannelAccount, ChannelAttachment, ChannelMessage, Conversation, Notification
from user.digital_crypto import (
    TokenEncryptionUnavailable,
    decrypt_token,
    encrypt_token,
    encryption_configured,
)

logger = logging.getLogger(__name__)

TIMEOUT = 30
FIRST_SYNC_DAYS = 30
BATCH = 50
MAX_RAW = 30 * 1024 * 1024
MAX_ATTACHMENT = 10 * 1024 * 1024
MAX_BODY = 20000
ALLOWED_ATTACHMENTS = {
    'application/pdf',
    'image/png',
    'image/jpeg',
    'image/gif',
    'image/webp',
    'text/plain',
    'text/csv',
    'application/zip',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.ms-excel',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
INLINE_IMAGES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}


# ── Safety ──────────────────────────────────────────────────────────────────


def clean_header(value: str, limit: int = 250) -> str:
    return re.sub(r'[\r\n\x00]+', ' ', value or '').strip()[:limit]


def safe_filename(name: str) -> str:
    name = re.sub(r'[\\/\r\n\x00]+', '_', name or '').strip().strip('.')
    name = re.sub(r'[^\w.\- ()]', '_', name).replace('..', '_')
    return (name or 'piece-jointe')[:120]


def password_of(account) -> str:
    return decrypt_token(account.password_enc)


# ── Network edges ───────────────────────────────────────────────────────────


def _imap_connect(account, password):
    host = check_host(account.imap_host)
    if account.imap_ssl:
        conn = imaplib.IMAP4_SSL(
            host, account.imap_port, timeout=TIMEOUT, ssl_context=ssl.create_default_context()
        )
    else:
        conn = imaplib.IMAP4(host, account.imap_port, timeout=TIMEOUT)
        conn.starttls(ssl_context=ssl.create_default_context())
    conn.login(account.username, password)
    return conn


def fetch_new(account, password):
    """Return (uidvalidity, [(uid, raw message)]) for mail we have not read yet."""
    conn = _imap_connect(account, password)
    try:
        typ, _ = conn.select('INBOX', readonly=True)
        if typ != 'OK':
            raise imaplib.IMAP4.error('INBOX introuvable')
        validity = None
        _, values = conn.response('UIDVALIDITY')
        if values and values[0]:
            validity = int(values[0])
        last_uid = account.last_uid if validity == account.uidvalidity else 0
        if last_uid:
            typ, data = conn.uid('SEARCH', None, 'UID', f'{last_uid + 1}:*')
        else:
            since = (timezone.now() - timedelta(days=FIRST_SYNC_DAYS)).strftime('%d-%b-%Y')
            typ, data = conn.uid('SEARCH', None, 'SINCE', since)
        if typ != 'OK':
            raise imaplib.IMAP4.error('Recherche impossible')
        uids = sorted(int(u) for u in (data[0] or b'').split() if int(u) > last_uid)[:BATCH]
        found = []
        for uid in uids:
            typ, parts = conn.uid('FETCH', str(uid), '(BODY.PEEK[])')
            raw = None
            if typ == 'OK':
                for part in parts:
                    if isinstance(part, tuple):
                        raw = part[1]
            found.append((uid, raw))
        return validity, found
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001 - closing a broken connection
            pass


def smtp_send(account, password, message) -> None:
    host = check_host(account.smtp_host)
    context = ssl.create_default_context()
    if account.smtp_security == ChannelAccount.Security.SSL:
        server = smtplib.SMTP_SSL(host, account.smtp_port, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, account.smtp_port, timeout=TIMEOUT)
        server.starttls(context=context)
    try:
        server.login(account.username, password)
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass


BAD_CREDENTIALS = 'Adresse ou mot de passe refusé. Vérifiez le mot de passe d’application.'
NOT_FOUND = (
    'Nous n’avons pas réussi à trouver les serveurs de votre messagerie. '
    'Ouvrez les « Réglages avancés » et saisissez les informations données par votre hébergeur de messagerie.'
)


def is_auth_failure(exc) -> bool:
    """The server answered and said no to this address or password (not a network problem)."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return True
    if isinstance(exc, imaplib.IMAP4.error):
        text = str(exc).lower()
        return any(
            word in text
            for word in ('auth', 'login', 'credential', 'password', 'invalid', 'denied', 'failed')
        )
    return False


def friendly_error(exc) -> str:
    """A short, safe reason. Never the password, never a raw server banner."""
    if is_auth_failure(exc):
        return BAD_CREDENTIALS
    if isinstance(exc, (imaplib.IMAP4.error, smtplib.SMTPException)) and not isinstance(
        exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)
    ):
        return 'La messagerie a refusé la demande.'
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return 'La messagerie ne répond pas.'
    if isinstance(exc, ssl.SSLError):
        return 'Connexion sécurisée impossible (certificat ou port incorrect).'
    if isinstance(exc, (OSError, smtplib.SMTPException)):
        return 'Connexion à la messagerie impossible.'
    if isinstance(exc, TokenEncryptionUnavailable):
        return 'Le chiffrement des mots de passe n’est pas configuré.'
    if isinstance(exc, ValidationError):
        return 'Cette adresse de serveur n’est pas autorisée.'
    return 'Erreur inattendue.'


# ── Connecting ──────────────────────────────────────────────────────────────


def _port(value, default):
    try:
        port = int(value if value not in (None, '') else default)
    except (TypeError, ValueError):
        raise ValidationError({'error': 'Port invalide.'})
    if not 1 <= port <= 65535:
        raise ValidationError({'error': 'Port invalide.'})
    return port


def _fail(message, code, address='', provider_key=None):
    detail = {'error': message, 'code': code}
    if address:
        detail['help'] = email_providers.help_for(address, key=provider_key)
    return ValidationError(detail)


def _find_servers(account, password, found, manual):
    """Try each candidate until both the reading and the sending server accept the login.

    A server that answers "wrong password" stops the search: trying more hosts would only
    repeat a login the user got wrong.
    """
    unreachable = 0
    for host, port, use_ssl in found[email_providers.IMAP]:
        account.imap_host, account.imap_port, account.imap_ssl = host, port, use_ssl
        try:
            conn = _imap_connect(account, password)
        except Exception as exc:  # noqa: BLE001 - classified below
            if isinstance(exc, ValidationError):
                if manual:
                    raise
                unreachable += 1
                continue
            if is_auth_failure(exc):
                raise _fail(BAD_CREDENTIALS, 'bad_credentials', account.address, found.get('provider_key'))
            if manual:
                raise _fail(f'Lecture des messages : {friendly_error(exc)}', 'unreachable')
            unreachable += 1
            continue
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
        break
    else:
        raise _fail(NOT_FOUND, 'needs_advanced')
    for host, port, security in found[email_providers.SMTP]:
        account.smtp_host, account.smtp_port, account.smtp_security = host, port, security
        try:
            _smtp_check(account, password)
            return
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValidationError):
                if manual:
                    raise
                continue
            if is_auth_failure(exc):
                raise _fail(BAD_CREDENTIALS, 'bad_credentials', account.address, found.get('provider_key'))
            if manual:
                raise _fail(f'Envoi des réponses : {friendly_error(exc)}', 'unreachable')
    raise _fail(NOT_FOUND, 'needs_advanced')


def connect_account(supplier, data, owner=None) -> ChannelAccount:
    """Create or reconnect a mailbox. It is saved as connected only if both servers accept it.

    Only the address and password are needed: the servers are found from the address. The
    advanced settings are used when given, and only then.
    """
    if not encryption_configured():
        raise ValidationError(
            {'error': 'Le chiffrement des mots de passe n’est pas configuré sur le serveur.'}
        )
    address = clean_header(data.get('address'), 254).lower()
    password = data.get('password') or ''
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', address):
        raise ValidationError({'error': 'Adresse e-mail invalide.'})
    if not password:
        raise ValidationError({'error': 'Le mot de passe d’application est obligatoire.'})
    account = ChannelAccount.objects.filter(supplier=supplier, address=address).first()
    if account is None:
        account = ChannelAccount(supplier=supplier, address=address)
    account.label = clean_header(data.get('label'), 80)
    account.username = clean_header(data.get('username'), 254) or address
    account.signature = (data.get('signature') or '')[:1000]
    account.owner = owner

    manual = bool(data.get('imapHost') or data.get('smtpHost'))
    if manual:
        security = data.get('smtpSecurity') or ChannelAccount.Security.SSL
        if security not in ChannelAccount.Security.values:
            raise ValidationError({'error': 'Sécurité d’envoi inconnue.'})
        if not (data.get('imapHost') and data.get('smtpHost')):
            raise ValidationError({'error': 'Indiquez les deux serveurs, ou aucun.'})
        found = {
            email_providers.IMAP: [
                (
                    check_host(data.get('imapHost')),
                    _port(data.get('imapPort'), 993),
                    data.get('imapSsl', True) is not False,
                )
            ],
            email_providers.SMTP: [
                (
                    check_host(data.get('smtpHost')),
                    _port(data.get('smtpPort'), 465 if security == 'ssl' else 587),
                    security,
                )
            ],
        }
    else:
        found = email_providers.candidates(address)
        # Detected hosts are checked like typed ones: nothing inside our network.
        for kind in (email_providers.IMAP, email_providers.SMTP):
            safe = []
            for entry in found[kind]:
                try:
                    check_host(entry[0])
                except ValidationError:
                    continue
                safe.append(entry)
            found[kind] = safe
    try:
        _find_servers(account, password, found, manual)
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 - reported to the manager, in plain words
        logger.info('E-mail connection refused for supplier %s: %s', supplier.pk, type(exc).__name__)
        raise _fail(friendly_error(exc), 'unreachable')
    account.password_enc = encrypt_token(password)
    account.status = ChannelAccount.Status.CONNECTED
    account.last_error = ''
    account.save()
    return account


def _smtp_check(account, password):
    host = check_host(account.smtp_host)
    context = ssl.create_default_context()
    if account.smtp_security == ChannelAccount.Security.SSL:
        server = smtplib.SMTP_SSL(host, account.smtp_port, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, account.smtp_port, timeout=TIMEOUT)
        server.starttls(context=context)
    try:
        server.login(account.username, password)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass


def disconnect_account(account) -> None:
    """Stop reading and sending and forget the password. Conversations stay."""
    account.status = ChannelAccount.Status.DISABLED
    account.password_enc = ''
    account.last_error = ''
    account.save(update_fields=['status', 'password_enc', 'last_error', 'updated_at'])


# ── Reading ─────────────────────────────────────────────────────────────────


def _normalize_subject(subject: str) -> str:
    text = (subject or '').strip().lower()
    while True:
        stripped = re.sub(r'^(re|fw|fwd|tr|rép|réf)\s*:\s*', '', text)
        if stripped == text:
            return re.sub(r'\s+', ' ', text)
        text = stripped


def _ids(value: str) -> list[str]:
    return re.findall(r'<[^<>\s]+>', value or '')


def _body_of(msg) -> str:
    part = msg.get_body(preferencelist=('plain',))
    text = ''
    if part is not None:
        text = part.get_content()
    else:
        html = msg.get_body(preferencelist=('html',))
        if html is not None:
            text = strip_tags(html.get_content())
    return re.sub(r'\n{3,}', '\n\n', text.replace('\r\n', '\n')).strip()[:MAX_BODY]


def _sent_at(msg):
    try:
        when = parsedate_to_datetime(str(msg['Date']))
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt_timezone.utc)
        return min(when, timezone.now())
    except (TypeError, ValueError):
        return timezone.now()


def _find_thread(account, in_reply_to, references, address, subject):
    """Headers first. Subject + same person + recent is only the fallback; never subject alone."""
    wanted = _ids(in_reply_to) + _ids(references)
    if wanted:
        hit = (
            ChannelMessage.objects.filter(account=account, message_id__in=wanted)
            .select_related('conversation')
            .order_by('-sent_at')
            .first()
        )
        if hit:
            return hit.conversation
    normal = _normalize_subject(subject)
    if normal and address:
        since = timezone.now() - timedelta(days=30)
        for candidate in Conversation.objects.filter(
            channel_account=account, contact_address=address, last_message_at__gte=since
        ).order_by('-last_message_at')[:20]:
            if _normalize_subject(candidate.subject) == normal:
                return candidate
    return None


def ingest(account, raw: bytes, announce=True):
    """Store one received e-mail. Returns the ChannelMessage, or None when skipped."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    message_id = (_ids(str(msg['Message-ID'] or '')) or [''])[0]
    name, address = parseaddr(str(msg['From'] or ''))
    address = address.strip().lower()
    if not address:
        return None
    if address == account.address.lower():
        # Our own copy (sent from another program): not a customer message.
        return None
    if not message_id:
        message_id = f'<noid-{abs(hash((address, str(msg["Date"]), str(msg["Subject"]))))}@local>'
    if ChannelMessage.objects.filter(account=account, message_id=message_id).exists():
        return None
    subject = clean_header(str(msg['Subject'] or ''), 255)
    when = _sent_at(msg)
    in_reply_to = clean_header(str(msg['In-Reply-To'] or ''), 255)
    references = ' '.join(_ids(str(msg['References'] or '')))[:2000]
    with transaction.atomic():
        conversation = _find_thread(account, in_reply_to, references, address, subject)
        created = conversation is None
        if created:
            conversation = Conversation.objects.create(
                supplier=account.supplier,
                channel=Conversation.Channel.EMAIL,
                kind=Conversation.Kind.EMAIL,
                source_key=f'email:{account.pk}:{message_id}'[:120],
                channel_account=account,
                subject=subject,
                contact_name=clean_header(name, 160),
                contact_address=address,
                assigned_to=account.owner if account.owner_id else None,
                last_message_at=when,
                last_inbound_at=when,
            )
        try:
            stored = ChannelMessage.objects.create(
                conversation=conversation,
                account=account,
                direction=ChannelMessage.Direction.IN,
                message_id=message_id,
                in_reply_to=in_reply_to,
                references=references,
                from_name=clean_header(name, 160),
                from_address=address,
                to_address=account.address,
                subject=subject,
                body=_body_of(msg),
                sent_at=when,
            )
        except IntegrityError:
            return None
        _store_attachments(stored, msg)
        if not created:
            previous = conversation.last_inbound_at
            conversation.last_message_at = max(conversation.last_message_at, when)
            conversation.last_inbound_at = max(filter(None, [previous, when]))
            if conversation.status in (Conversation.Status.RESOLVED, Conversation.Status.ARCHIVED):
                conversation.status = Conversation.Status.OPEN
            conversation.save()
    if announce:
        inbox.notify(
            conversation,
            Notification.Kind.NEW_MESSAGE,
            f'Nouvel e-mail de {conversation.contact_name or address} : {conversation.subject or "(sans objet)"}'[:250],
        )
    return stored


def _store_attachments(stored, msg) -> None:
    for part in msg.iter_attachments():
        content_type = part.get_content_type()
        filename = safe_filename(part.get_filename() or '')
        if content_type not in ALLOWED_ATTACHMENTS:
            continue
        data = part.get_payload(decode=True) or b''
        if not data or len(data) > MAX_ATTACHMENT:
            continue
        attachment = ChannelAttachment(
            message=stored, filename=filename, content_type=content_type, size=len(data)
        )
        attachment.file.save(filename, ContentFile(data), save=False)
        attachment.save()


def sync_account(account) -> int:
    """Read new mail for one mailbox. Returns how many e-mails were stored."""
    if account.status == ChannelAccount.Status.DISABLED:
        return 0
    first = account.last_sync_at is None
    try:
        validity, found = fetch_new(account, password_of(account))
    except Exception as exc:  # noqa: BLE001 - recorded and shown, never hidden
        logger.warning('E-mail sync failed for account %s: %s', account.pk, type(exc).__name__)
        _mark_error(account, friendly_error(exc))
        return 0
    stored = 0
    highest = account.last_uid if validity == account.uidvalidity else 0
    for uid, raw in found:
        if raw and len(raw) <= MAX_RAW:
            try:
                if ingest(account, raw, announce=not first):
                    stored += 1
            except Exception:  # noqa: BLE001 - one bad e-mail must not block the rest
                logger.exception('Could not read e-mail uid %s of account %s', uid, account.pk)
        highest = max(highest, uid)
    account.uidvalidity = validity
    account.last_uid = highest
    account.last_sync_at = timezone.now()
    account.status = ChannelAccount.Status.CONNECTED
    account.last_error = ''
    account.save(update_fields=['uidvalidity', 'last_uid', 'last_sync_at', 'status', 'last_error', 'updated_at'])
    return stored


def _mark_error(account, reason) -> None:
    was_ok = account.status != ChannelAccount.Status.ERROR
    account.status = ChannelAccount.Status.ERROR
    account.last_error = reason[:255]
    account.save(update_fields=['status', 'last_error', 'updated_at'])
    if was_ok:
        users, manager_ids = inbox.team_users(account.supplier)
        inbox.notify(
            None,
            Notification.Kind.SYNC_FAILED,
            f'La boîte {account.address} ne se synchronise plus : {reason}'[:250],
            recipients=list(users.filter(pk__in=manager_ids)),
            supplier=account.supplier,
        )


# ── Sending ─────────────────────────────────────────────────────────────────


def send_email_reply(conversation, user, content) -> ChannelMessage:
    account = conversation.channel_account
    if account is None or account.status != ChannelAccount.Status.CONNECTED:
        raise ValidationError({'error': 'La boîte e-mail de cette conversation n’est pas connectée.'})
    last = (
        conversation.channel_messages.filter(direction=ChannelMessage.Direction.IN)
        .order_by('-sent_at')
        .first()
    )
    subject = clean_header(conversation.subject or '(sans objet)', 240)
    if not re.match(r'(?i)^re\s*:', subject):
        subject = f'Re: {subject}'
    signature = (account.signature or '').strip()
    body = content if not signature else f'{content}\n\n-- \n{signature}'
    message = EmailMessage()
    message['From'] = f'{clean_header(inbox.person_name(user), 80)} <{account.address}>'
    message['To'] = conversation.contact_address
    message['Subject'] = subject
    message['Date'] = formatdate(localtime=False)
    message_id = make_msgid(domain=account.address.split('@', 1)[1])
    message['Message-ID'] = message_id
    if last:
        message['In-Reply-To'] = last.message_id
        message['References'] = ' '.join(
            dict.fromkeys(_ids(last.references) + [last.message_id])
        )[:2000]
    message.set_content(body)
    try:
        smtp_send(account, password_of(account), message)
    except Exception as exc:  # noqa: BLE001 - nothing is stored: no fake "sent"
        logger.warning('E-mail send failed for account %s: %s', account.pk, type(exc).__name__)
        raise ValidationError({'error': f'L’e-mail n’a pas été envoyé. {friendly_error(exc)}'})
    with transaction.atomic():
        stored = ChannelMessage.objects.create(
            conversation=conversation,
            account=account,
            direction=ChannelMessage.Direction.OUT,
            message_id=message_id,
            in_reply_to=last.message_id if last else '',
            references=message.get('References', '') or '',
            from_name=inbox.person_name(user),
            from_address=account.address,
            to_address=conversation.contact_address,
            subject=subject,
            body=body,
            sent_at=timezone.now(),
            sent_by=user,
            is_read=True,
        )
        conversation.last_message_at = stored.sent_at
        if conversation.status in (
            Conversation.Status.OPEN,
            Conversation.Status.RESOLVED,
            Conversation.Status.ARCHIVED,
        ):
            conversation.status = Conversation.Status.PENDING
        conversation.save()
    return stored
