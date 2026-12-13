"""SpaceMail: reads the inbox over IMAP and sends replies.

Replies go through Resend (HTTPS) when RESEND_API_KEY is set, because the production
host blocks outbound SMTP, and through SpaceMail's SMTP server otherwise.

The mailbox is opened read-only: nothing is marked as read, moved or deleted.
Sent replies are kept in the Hub; they are not copied to SpaceMail's "Sent" folder.

Environment variables:
  HUB_IMAP_PASSWORD  required
  HUB_IMAP_USER      default contact@paknomik.com
  HUB_IMAP_HOST      default mail.spacemail.com
  HUB_IMAP_PORT      default 993
  HUB_SMTP_HOST      default mail.spacemail.com
  HUB_SMTP_PORT      default 465
"""

import hashlib
import imaplib
import logging
import os
import re
import smtplib
import ssl
from datetime import timedelta, timezone as dt_timezone
from email import message_from_bytes, policy
from email.message import EmailMessage as OutgoingMail
from email.utils import formataddr, formatdate, getaddresses, make_msgid, parsedate_to_datetime
from html.parser import HTMLParser

from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage as DjangoMail, get_connection
from django.core.validators import validate_email
from django.utils import timezone

from communication_hub.models import EmailMessage

logger = logging.getLogger(__name__)

DEFAULT_USER = 'contact@paknomik.com'
DEFAULT_HOST = 'mail.spacemail.com'
DEFAULT_DAYS = 30
#: New mails stored in one run, so a web request stays short.
MAX_NEW_PER_RUN = 50
#: Above this size only the headers are downloaded.
MAX_SIZE = 15 * 1024 * 1024
MAX_BODY = 20_000
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


class MailboxError(Exception):
    """The message is shown to staff."""


def config() -> dict:
    return {
        'user': os.getenv('HUB_IMAP_USER', '').strip() or DEFAULT_USER,
        'password': os.getenv('HUB_IMAP_PASSWORD', ''),
        'host': os.getenv('HUB_IMAP_HOST', '').strip() or DEFAULT_HOST,
        'port': int(os.getenv('HUB_IMAP_PORT', '') or 993),
        'smtp_host': os.getenv('HUB_SMTP_HOST', '').strip() or DEFAULT_HOST,
        'smtp_port': int(os.getenv('HUB_SMTP_PORT', '') or 465),
    }


def _configured() -> dict:
    settings = config()
    if not settings['password']:
        raise MailboxError(
            "La boîte e-mail n'est pas encore configurée : "
            'ajoutez HUB_IMAP_PASSWORD dans le fichier .env.'
        )
    return settings


def send_reply(thread_key, body, sender) -> EmailMessage:
    """Mail `body` to the person who last wrote in this thread, then record it."""
    settings = _configured()
    thread = EmailMessage.objects.filter(thread_key=thread_key).order_by('-sent_at', '-id')
    received = thread.filter(is_outbound=False).first()
    parent = received or thread.first()
    if parent is None:
        raise MailboxError("Cette conversation n'a pas d'e-mail auquel répondre.")
    recipient = received.from_address if received else parent.to_addresses.split(',')[0].strip()
    try:
        validate_email(recipient)
    except ValidationError as error:
        raise MailboxError("L'adresse du destinataire n'est pas valide.") from error

    subject = parent.subject
    if not subject.lower().startswith('re:'):
        subject = f'Re: {subject}'[:255]
    message_id = make_msgid(domain=settings['user'].rsplit('@', 1)[-1])
    headers = {'Message-ID': message_id, 'In-Reply-To': parent.message_id,
               'References': parent.message_id}
    if django_settings.RESEND_API_KEY:
        _send_with_resend(settings['user'], recipient, subject, body, headers, thread_key)
    else:
        _send_with_smtp(settings, recipient, subject, body, headers, thread_key)

    return EmailMessage.objects.create(
        message_id=message_id,
        thread_key=thread_key,
        from_name='Paknomik',
        from_address=settings['user'],
        to_addresses=recipient,
        subject=subject,
        body=body,
        is_outbound=True,
        sent_by=sender,
        sent_at=timezone.now(),
    )


def _send_with_resend(address, recipient, subject, body, headers, thread_key):
    mail = DjangoMail(
        subject,
        body,
        formataddr(('Paknomik', address)),
        [recipient],
        reply_to=[address],
        headers=headers,
        connection=get_connection('user.email_backends.ResendEmailBackend'),
    )
    try:
        mail.send()
    except OSError as error:
        logger.exception('Resend refused a reply in thread %s', thread_key)
        if str(error).startswith(('Resend HTTP 401', 'Resend HTTP 403')):
            raise MailboxError(
                "Resend refuse l'envoi : vérifiez la clé et le domaine paknomik.com."
            ) from error
        raise MailboxError("L'e-mail n'a pas pu être envoyé. Réessayez.") from error


def _send_with_smtp(settings, recipient, subject, body, headers, thread_key):
    mail = OutgoingMail()
    mail['From'] = formataddr(('Paknomik', settings['user']))
    mail['To'] = recipient
    mail['Subject'] = subject
    mail['Date'] = formatdate(localtime=True)
    for name, value in headers.items():
        mail[name] = value
    mail.set_content(body)

    try:
        with smtplib.SMTP_SSL(
            settings['smtp_host'],
            settings['smtp_port'],
            context=ssl.create_default_context(),
            timeout=30,
        ) as server:
            server.login(settings['user'], settings['password'])
            server.send_message(mail)
    except smtplib.SMTPAuthenticationError as error:
        raise MailboxError("L'envoi a été refusé : vérifiez le mot de passe.") from error
    except smtplib.SMTPRecipientsRefused as error:
        raise MailboxError(f"Le serveur refuse l'adresse {recipient}.") from error
    except (OSError, smtplib.SMTPException) as error:
        logger.exception('Could not send a reply in thread %s', thread_key)
        raise MailboxError("L'e-mail n'a pas pu être envoyé. Réessayez.") from error


def fetch(days=DEFAULT_DAYS, limit=MAX_NEW_PER_RUN) -> dict:
    """Store the mails of the last `days` days that the Hub does not have yet."""
    settings = _configured()
    try:
        connection = imaplib.IMAP4_SSL(
            settings['host'],
            settings['port'],
            # imaplib does not check the certificate unless given a context.
            ssl_context=ssl.create_default_context(),
            timeout=30,
        )
    except (OSError, imaplib.IMAP4.error) as error:
        raise MailboxError('Impossible de joindre le serveur e-mail.') from error
    try:
        try:
            connection.login(settings['user'], settings['password'])
        except (imaplib.IMAP4.error, UnicodeError) as error:
            raise MailboxError(
                f"Connexion refusée pour {settings['user']} : vérifiez le mot de passe."
            ) from error
        try:
            return _read_inbox(connection, settings['user'].lower(), days, limit)
        except (OSError, imaplib.IMAP4.error) as error:
            raise MailboxError('La lecture de la boîte e-mail a échoué.') from error
    finally:
        try:
            connection.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def _read_inbox(connection, own_address, days, limit) -> dict:
    _expect_ok(connection.select('INBOX', readonly=True))
    since = timezone.now() - timedelta(days=days)
    date = f'{since.day:02d}-{MONTHS[since.month - 1]}-{since.year}'
    data = _expect_ok(connection.uid('search', None, 'SINCE', date))
    uids = data[0].split() if data and data[0] else []

    new = failed = remaining = 0
    # Oldest first, so a reply is stored after the mail it answers.
    for position, uid in enumerate(uids):
        if new >= limit:
            remaining = len(uids) - position
            break
        try:
            if _store(connection, uid, own_address):
                new += 1
        except (OSError, imaplib.IMAP4.abort):
            raise
        except Exception:
            # One malformed mail must not block the others.
            logger.exception('Could not read mail UID %s', uid)
            failed += 1
    return {'new': new, 'failed': failed, 'remaining': remaining}


def _expect_ok(response):
    status, data = response
    if status != 'OK':
        raise imaplib.IMAP4.error(f'IMAP answered {status}')
    return data


def _literal(data) -> bytes:
    for part in data:
        if isinstance(part, tuple):
            return part[1]
    raise ValueError('IMAP answer without content')


def _size(data) -> int:
    # The size may come before or after the headers, depending on the server.
    for part in data:
        text = part[0] if isinstance(part, tuple) else part
        match = re.search(rb'RFC822\.SIZE (\d+)', text or b'')
        if match:
            return int(match.group(1))
    return 0


def _store(connection, uid, own_address) -> bool:
    data = _expect_ok(connection.uid('fetch', uid, '(RFC822.SIZE BODY.PEEK[HEADER])'))
    headers = message_from_bytes(_literal(data), policy=policy.default)
    message_id = _message_id(headers)
    if EmailMessage.objects.filter(message_id=message_id).exists():
        return False

    if _size(data) > MAX_SIZE:
        body, attachments = 'E-mail trop volumineux : ouvrez-le dans SpaceMail.', []
    else:
        raw = _literal(_expect_ok(connection.uid('fetch', uid, '(BODY.PEEK[])')))
        message = message_from_bytes(raw, policy=policy.default)
        body, attachments = _body(message), _attachment_names(message)

    senders = _addresses(headers, 'from')
    name, address = senders[0] if senders else ('', '')
    recipients = [value for _, value in _addresses(headers, 'to')]
    references = re.findall(r'<[^<>\s]+>', f"{_header(headers, 'references')} "
                                          f"{_header(headers, 'in-reply-to')}")
    _, created = EmailMessage.objects.get_or_create(
        message_id=message_id,
        defaults={
            'thread_key': _thread_key(message_id, references),
            'from_name': name[:150],
            'from_address': address[:254],
            'to_addresses': ', '.join(recipients)[:1000],
            'subject': (_header(headers, 'subject') or '(sans objet)')[:255],
            'body': body[:MAX_BODY],
            'attachment_names': attachments,
            'is_outbound': address.lower() == own_address,
            'sent_at': _date(headers),
        },
    )
    return created


def _header(message, name) -> str:
    try:
        return ' '.join(str(message.get(name, '')).split())
    except Exception:
        # The email package raises on some malformed headers.
        return ''


def _message_id(headers) -> str:
    value = _header(headers, 'message-id')
    if value and len(value) <= 255:
        return value
    seed = value or '|'.join(_header(headers, name) for name in ('from', 'date', 'subject'))
    return f"<sha256.{hashlib.sha256(seed.encode('utf-8', 'replace')).hexdigest()}>"


def _thread_key(message_id, references) -> str:
    """Join the thread of any mail this one refers to, otherwise start a new one."""
    if references:
        parent = (
            EmailMessage.objects.filter(message_id__in=references)
            .values_list('thread_key', flat=True)
            .first()
        )
        if parent:
            return parent
    return f"email:{hashlib.sha256(message_id.encode('utf-8', 'replace')).hexdigest()[:48]}"


def _addresses(headers, name) -> list[tuple[str, str]]:
    return [
        (display.replace('<', '').replace('>', '').strip(), address.strip())
        for display, address in getaddresses([_header(headers, name)])
        if address
    ]


def _date(headers):
    now = timezone.now()
    try:
        value = parsedate_to_datetime(_header(headers, 'date'))
    except (TypeError, ValueError, IndexError):
        return now
    if value is None:
        return now
    if timezone.is_naive(value):
        value = value.replace(tzinfo=dt_timezone.utc)
    # A wrong clock on the sender's side must not pin a mail to the top forever.
    return min(value, now)


class _TextExtractor(HTMLParser):
    SKIP = {'script', 'style', 'head', 'title'}
    BREAKS = {'br', 'p', 'div', 'tr', 'li', 'h1', 'h2', 'h3', 'table'}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BREAKS:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def _html_to_text(html) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return ''.join(parser.parts)


def _body(message) -> str:
    """Plain text only: HTML from a stranger is never stored or displayed."""
    part = message.get_body(preferencelist=('plain', 'html'))
    if part is None:
        return ''
    try:
        content = part.get_content()
    except (LookupError, UnicodeError):
        content = (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')
    if part.get_content_type() == 'text/html':
        content = _html_to_text(content)
    content = content.replace('\x00', '').replace('\r\n', '\n')
    return re.sub(r'\n\s*\n\s*\n+', '\n\n', content).strip()


def _attachment_names(message) -> list[str]:
    return [(part.get_filename() or 'sans nom')[:150] for part in message.iter_attachments()][:20]
