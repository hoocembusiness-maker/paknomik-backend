"""WhatsApp Business Platform (Cloud API): incoming webhook events and text replies.

Environment variables, all from the Meta app dashboard except the verify token,
which is any long random string you also type there:
  HUB_WHATSAPP_TOKEN            access token used to send
  HUB_WHATSAPP_PHONE_NUMBER_ID  id of the business number
  HUB_WHATSAPP_APP_SECRET       signs the webhook calls
  HUB_WHATSAPP_VERIFY_TOKEN     checked once when the webhook is registered
  HUB_GRAPH_API_VERSION         optional, default below
"""

import hashlib
import hmac
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from communication_hub.models import WhatsAppMessage

logger = logging.getLogger(__name__)

DEFAULT_API_VERSION = 'v25.0'
#: Meta only accepts free text this long after the contact's last message.
REPLY_WINDOW = timedelta(hours=24)
WINDOW_CLOSED = (
    'WhatsApp n’autorise une réponse libre que dans les 24 heures qui suivent '
    'le dernier message du contact.'
)
#: Error code Meta returns when that window is closed.
RE_ENGAGEMENT_CODE = 131047
TYPE_LABELS = {
    'image': 'Image',
    'video': 'Vidéo',
    'audio': 'Message vocal',
    'document': 'Document',
    'sticker': 'Autocollant',
    'location': 'Position',
    'contacts': 'Fiche contact',
}


class WhatsAppError(Exception):
    """The message is shown to staff."""


def config() -> dict:
    return {
        'token': os.getenv('HUB_WHATSAPP_TOKEN', '').strip(),
        'phone_number_id': os.getenv('HUB_WHATSAPP_PHONE_NUMBER_ID', '').strip(),
        'app_secret': os.getenv('HUB_WHATSAPP_APP_SECRET', '').strip(),
        'verify_token': os.getenv('HUB_WHATSAPP_VERIFY_TOKEN', '').strip(),
        'version': os.getenv('HUB_GRAPH_API_VERSION', '').strip() or DEFAULT_API_VERSION,
    }


def valid_signature(body: bytes, header: str, secret: str | None = None) -> bool:
    """Without the app secret nothing is accepted: anyone could post fake messages."""
    secret = config()['app_secret'] if secret is None else secret
    if not secret or not header.startswith('sha256='):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header[len('sha256='):].encode())


def thread_key(number: str) -> str:
    return f'whatsapp:{number}'


def receive(payload: dict):
    """Store the messages and delivery failures of one webhook call. Safe to replay."""
    own_number_id = config()['phone_number_id']
    for value in _values(payload):
        number_id = (value.get('metadata') or {}).get('phone_number_id')
        if own_number_id and number_id != own_number_id:
            continue
        names = {
            contact.get('wa_id'): (contact.get('profile') or {}).get('name', '')
            for contact in value.get('contacts') or []
        }
        for message in value.get('messages') or []:
            _store(message, names)
        for state in value.get('statuses') or []:
            if state.get('status') == 'failed':
                _mark_failed(state.get('id'))


def _values(payload):
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            if change.get('field') == 'messages':
                yield change.get('value') or {}


def _store(message, names):
    message_id = str(message.get('id') or '')[:255]
    number = ''.join(c for c in str(message.get('from') or '') if c.isdigit())[:20]
    if not message_id or not number:
        return
    WhatsAppMessage.objects.get_or_create(
        message_id=message_id,
        defaults={
            'contact_number': number,
            'contact_name': str(names.get(message.get('from')) or '')[:150],
            'body': _body(message)[:5000],
            'sent_at': _sent_at(message.get('timestamp')),
        },
    )


def _body(message) -> str:
    kind = message.get('type')
    if kind == 'text':
        return str((message.get('text') or {}).get('body') or '')
    if kind == 'button':
        return str((message.get('button') or {}).get('text') or '')
    if kind == 'interactive':
        reply = message.get('interactive') or {}
        choice = reply.get('button_reply') or reply.get('list_reply') or {}
        return str(choice.get('title') or '[Réponse à un menu]')
    detail = message.get(kind) if isinstance(message.get(kind), dict) else {}
    caption = detail.get('caption') or detail.get('filename') or ''
    label = TYPE_LABELS.get(kind, 'Message non pris en charge')
    return f'[{label}] {caption}'.strip()


def _sent_at(value):
    now = timezone.now()
    try:
        sent = datetime.fromtimestamp(int(value), tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return now
    return min(sent, now)


def _mark_failed(message_id):
    for message in WhatsAppMessage.objects.filter(message_id=message_id, is_outbound=True):
        message.failed = True
        message.save(update_fields=['failed'])


def send_reply(number: str, body: str, sender) -> WhatsAppMessage:
    settings = config()
    if not settings['token'] or not settings['phone_number_id']:
        raise WhatsAppError('WhatsApp n’est pas encore configuré.')
    received = WhatsAppMessage.objects.filter(
        contact_number=number, is_outbound=False, sent_at__gte=timezone.now() - REPLY_WINDOW
    )
    last = received.order_by('-sent_at').first()
    if last is None:
        raise WhatsAppError(WINDOW_CLOSED)

    request = urllib.request.Request(
        f"https://graph.facebook.com/{settings['version']}/"
        f"{settings['phone_number_id']}/messages",
        data=json.dumps(
            {
                'messaging_product': 'whatsapp',
                'to': number,
                'type': 'text',
                'text': {'body': body},
            }
        ).encode(),
        headers={
            'Authorization': f"Bearer {settings['token']}",
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            message_id = json.load(response)['messages'][0]['id']
    except urllib.error.HTTPError as error:
        raise WhatsAppError(_explain(error)) from error
    except (OSError, ValueError, KeyError, IndexError) as error:
        logger.exception('Could not send a WhatsApp reply')
        raise WhatsAppError('Le message WhatsApp n’a pas pu être envoyé.') from error

    return WhatsAppMessage.objects.create(
        message_id=message_id,
        contact_number=number,
        contact_name=last.contact_name,
        body=body,
        is_outbound=True,
        sent_by=sender,
        sent_at=timezone.now(),
    )


def _explain(error) -> str:
    try:
        code = json.load(error)['error']['code']
    except (ValueError, KeyError, TypeError, OSError):
        code = None
    # The status and code are enough to diagnose; the request holds the token.
    logger.warning('WhatsApp refused a reply: HTTP %s, code %s', error.code, code)
    if code == RE_ENGAGEMENT_CODE:
        return WINDOW_CLOSED
    if error.code == 401 or code == 190:
        return 'WhatsApp refuse la connexion : le jeton d’accès a peut-être expiré.'
    return 'WhatsApp a refusé le message.'
