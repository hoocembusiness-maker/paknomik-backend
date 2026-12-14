"""WhatsApp Business Platform (Cloud API): incoming webhook events, replies and files.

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
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from communication_hub.models import WhatsAppFile, WhatsAppMessage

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
MEDIA_KINDS = ('image', 'video', 'audio', 'document', 'sticker')
MB = 1024 * 1024
MAX_FILE = 16 * MB
#: What staff can send, by extension: (WhatsApp message type, MIME type, size limit).
SENDABLE = {
    'jpg': ('image', 'image/jpeg', 5 * MB),
    'jpeg': ('image', 'image/jpeg', 5 * MB),
    'png': ('image', 'image/png', 5 * MB),
    'mp4': ('video', 'video/mp4', MAX_FILE),
    'mp3': ('audio', 'audio/mpeg', MAX_FILE),
    'm4a': ('audio', 'audio/mp4', MAX_FILE),
    'ogg': ('audio', 'audio/ogg', MAX_FILE),
    'pdf': ('document', 'application/pdf', MAX_FILE),
    'doc': ('document', 'application/msword', MAX_FILE),
    'docx': (
        'document',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        MAX_FILE,
    ),
    'xls': ('document', 'application/vnd.ms-excel', MAX_FILE),
    'xlsx': (
        'document',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        MAX_FILE,
    ),
    'pptx': (
        'document',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation',
        MAX_FILE,
    ),
    'txt': ('document', 'text/plain', MAX_FILE),
}
MAX_CAPTION = 1024
#: The access token is only ever sent to these hosts.
MEDIA_HOSTS = ('.facebook.com', '.fbsbx.com', '.fbcdn.net', '.whatsapp.net')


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
    stored, created = WhatsAppMessage.objects.get_or_create(
        message_id=message_id,
        defaults={
            'contact_number': number,
            'contact_name': str(names.get(message.get('from')) or '')[:150],
            'body': _body(message)[:5000],
            'sent_at': _sent_at(message.get('timestamp')),
            **_media(message),
        },
    )
    if created and stored.media_id:
        try:
            load_file(stored)
        except WhatsAppError as error:
            # Tried again when staff opens the file.
            logger.warning('WhatsApp file of message %s not fetched: %s', stored.pk, error)


def _media(message) -> dict:
    kind = message.get('type')
    detail = message.get(kind) if kind in MEDIA_KINDS else None
    if not isinstance(detail, dict) or not detail.get('id'):
        return {}
    # "audio/ogg; codecs=opus" -> "audio/ogg"
    mime = str(detail.get('mime_type') or '').split(';')[0].strip().lower()[:100]
    mime = mime or 'application/octet-stream'
    name = str(detail.get('filename') or '') or f'{kind}.{_extension(mime)}'
    return {'media_id': str(detail['id'])[:100], 'media_type': mime, 'media_name': name[:255]}


def _extension(mime) -> str:
    known = next((ext for ext, (_, value, _) in SENDABLE.items() if value == mime), None)
    return known or {'image/webp': 'webp', 'audio/amr': 'amr'}.get(mime, 'bin')


def load_file(message) -> bytes:
    """The content of a message's photo or file, fetched from Meta the first time."""
    saved = WhatsAppFile.objects.filter(message=message).first()
    if saved is not None:
        return bytes(saved.data)
    settings = config()
    if not message.media_id or not settings['token']:
        raise WhatsAppError('Ce fichier n’est pas disponible.')
    unavailable = 'WhatsApp ne fournit plus ce fichier. Ouvrez-le sur le téléphone.'
    try:
        media_id = urllib.parse.quote(message.media_id, safe='')
        with _open(f"{_graph(settings)}/{media_id}", settings) as response:
            url = str(json.load(response)['url'])
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or not f'.{parsed.hostname}'.endswith(MEDIA_HOSTS):
            raise WhatsAppError(unavailable)
        with _open(url, settings) as response:
            data = response.read(MAX_FILE + 1)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise WhatsAppError(unavailable) from error
    if len(data) > MAX_FILE:
        raise WhatsAppError('Fichier trop volumineux : ouvrez-le sur le téléphone.')
    WhatsAppFile.objects.get_or_create(message=message, defaults={'data': data})
    return data


def _graph(settings) -> str:
    return f"https://graph.facebook.com/{settings['version']}"


def _open(url, settings, data=None, content_type=None):
    request = urllib.request.Request(url, data=data, method='POST' if data else 'GET')
    # Not forwarded if the server redirects.
    request.add_unredirected_header('Authorization', f"Bearer {settings['token']}")
    request.add_header('User-Agent', 'Paknomik')
    if content_type:
        request.add_header('Content-Type', content_type)
    return urllib.request.urlopen(request, timeout=20)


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


def send_reply(number: str, body: str, sender, upload=None) -> WhatsAppMessage:
    settings = config()
    if not settings['token'] or not settings['phone_number_id']:
        raise WhatsAppError('WhatsApp n’est pas encore configuré.')
    received = WhatsAppMessage.objects.filter(
        contact_number=number, is_outbound=False, sent_at__gte=timezone.now() - REPLY_WINDOW
    )
    last = received.order_by('-sent_at').first()
    if last is None:
        raise WhatsAppError(WINDOW_CLOSED)

    content, media, data = {'type': 'text', 'text': {'body': body}}, {}, None
    if upload is not None:
        kind, mime, name, data = _check_upload(upload, body)
    try:
        if upload is not None:
            media_id = _upload(settings, name, mime, data)
            detail = {'id': media_id}
            if body:
                detail['caption'] = body
            if kind == 'document':
                detail['filename'] = name
            content = {'type': kind, kind: detail}
            media = {'media_id': media_id, 'media_type': mime, 'media_name': name}
            label = f'[{TYPE_LABELS[kind]}] {body or (name if kind == "document" else "")}'
            body = label.strip()
        payload = {'messaging_product': 'whatsapp', 'to': number, **content}
        with _open(
            f"{_graph(settings)}/{settings['phone_number_id']}/messages",
            settings,
            data=json.dumps(payload).encode(),
            content_type='application/json',
        ) as response:
            message_id = json.load(response)['messages'][0]['id']
    except urllib.error.HTTPError as error:
        raise WhatsAppError(_explain(error)) from error
    except (OSError, ValueError, KeyError, IndexError) as error:
        logger.exception('Could not send a WhatsApp reply')
        raise WhatsAppError('Le message WhatsApp n’a pas pu être envoyé.') from error

    sent = WhatsAppMessage.objects.create(
        message_id=message_id,
        contact_number=number,
        contact_name=last.contact_name,
        body=body,
        is_outbound=True,
        sent_by=sender,
        sent_at=timezone.now(),
        **media,
    )
    if data is not None:
        WhatsAppFile.objects.create(message=sent, data=data)
    return sent


def _check_upload(upload, caption):
    """(message type, MIME type, file name, content) of a file staff wants to send."""
    name = ''.join(c for c in upload.name if c.isprintable() and c not in '"\\')[-200:]
    extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if extension not in SENDABLE:
        raise WhatsAppError(
            'Type de fichier non accepté. Envoyez une photo (JPG, PNG), une vidéo MP4, '
            'un son (MP3, M4A, OGG), un PDF ou un document Office.'
        )
    kind, mime, limit = SENDABLE[extension]
    if upload.size > limit:
        raise WhatsAppError(f'Fichier trop volumineux ({limit // MB} Mo maximum).')
    if not upload.size:
        raise WhatsAppError('Ce fichier est vide.')
    if caption and kind == 'audio':
        raise WhatsAppError('WhatsApp n’accepte pas de texte avec un son : envoyez-le à part.')
    if len(caption) > MAX_CAPTION:
        raise WhatsAppError(f'Texte trop long avec un fichier ({MAX_CAPTION} caractères maximum).')
    return kind, mime, name, upload.read()


def _upload(settings, name, mime, data) -> str:
    """Give the file to Meta, which returns the id a message can point to."""
    boundary = uuid.uuid4().hex
    fields = ''.join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
        for key, value in (('messaging_product', 'whatsapp'), ('type', mime))
    )
    head = (
        f'{fields}--{boundary}\r\n'
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
        f'Content-Type: {mime}\r\n\r\n'
    )
    with _open(
        f"{_graph(settings)}/{settings['phone_number_id']}/media",
        settings,
        data=head.encode() + data + f'\r\n--{boundary}--\r\n'.encode(),
        content_type=f'multipart/form-data; boundary={boundary}',
    ) as response:
        return str(json.load(response)['id'])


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
