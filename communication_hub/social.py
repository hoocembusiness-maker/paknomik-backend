"""Facebook Messenger and Instagram direct messages: webhook events and text replies.

Both come from the same Meta app and share the webhook verify token
(HUB_WHATSAPP_VERIFY_TOKEN).

  HUB_MESSENGER_PAGE_TOKEN  access token of the Facebook Page
  HUB_INSTAGRAM_TOKEN       either kind of Instagram messaging token:
                            "Facebook login" (token of the linked Page) or
                            "Instagram login" (starts with IG)
  HUB_INSTAGRAM_APP_SECRET  only for "Instagram login", which signs with its own secret
"""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from communication_hub.models import SocialMessage

logger = logging.getLogger(__name__)

REPLY_WINDOW = timedelta(hours=24)
#: How long after a reply an identical message from the Page counts as its echo.
ECHO_DELAY = timedelta(minutes=2)
#: Error subcodes Meta returns when that window is closed (Messenger, Instagram).
OUTSIDE_WINDOW_SUBCODES = {2018278, 2534022}


@dataclass(frozen=True)
class Network:
    platform: str
    label: str
    #: `object` field of its webhook calls.
    webhook_object: str
    token_env: str
    host: str
    profile_fields: str

    @property
    def token(self) -> str:
        return os.getenv(self.token_env, '').strip()

    def url(self, path) -> str:
        version = os.getenv('HUB_GRAPH_API_VERSION', '').strip() or 'v25.0'
        # Instagram-login tokens only work on Instagram's own host.
        host = 'https://graph.instagram.com' if self.token.startswith('IG') else self.host
        return f'{host}/{version}/{path}'

    @property
    def window_closed(self) -> str:
        return (
            f'{self.label} n’autorise une réponse que dans les 24 heures qui suivent '
            'le dernier message du contact.'
        )


MESSENGER = Network(
    platform=SocialMessage.Platform.MESSENGER,
    label='Messenger',
    webhook_object='page',
    token_env='HUB_MESSENGER_PAGE_TOKEN',
    host='https://graph.facebook.com',
    profile_fields='first_name,last_name',
)
INSTAGRAM = Network(
    platform=SocialMessage.Platform.INSTAGRAM,
    label='Instagram',
    webhook_object='instagram',
    token_env='HUB_INSTAGRAM_TOKEN',
    host='https://graph.facebook.com',
    profile_fields='name,username',
)
NETWORKS = {network.platform: network for network in (MESSENGER, INSTAGRAM)}


class SocialError(Exception):
    """The message is shown to staff."""


def receive(network: Network, payload: dict):
    """Store the messages of one webhook call. Safe to replay."""
    if payload.get('object') != network.webhook_object:
        return
    for entry in payload.get('entry') or []:
        for event in entry.get('messaging') or []:
            _store(network, event)


def _store(network, event):
    message = event.get('message')
    postback = event.get('postback')
    if message:
        message_id, body = message.get('mid'), _body(message)
    elif postback:
        message_id, body = postback.get('mid'), str(postback.get('title') or '')
    else:
        # Delivery and read receipts.
        return
    # An "echo" is what the Page sent, from the Hub or from Meta's own inbox.
    echo = bool(message and message.get('is_echo'))
    contact = (event.get('recipient') if echo else event.get('sender')) or {}
    contact_id = ''.join(c for c in str(contact.get('id') or '') if c.isdigit())[:40]
    message_id = str(message_id or '')[:255]
    if not message_id or not contact_id:
        return
    if SocialMessage.objects.filter(message_id=message_id).exists():
        return
    if echo and _sent_from_hub(network.platform, contact_id, body[:5000]):
        return
    SocialMessage.objects.get_or_create(
        message_id=message_id,
        defaults={
            'platform': network.platform,
            'contact_id': contact_id,
            'contact_name': _contact_name(network, contact_id),
            'body': body[:5000],
            'is_outbound': echo,
            'sent_at': _sent_at(event.get('timestamp')),
        },
    )


def _sent_from_hub(platform, contact_id, body) -> bool:
    """Instagram can echo a reply under another id than the one returned when sending it."""
    return SocialMessage.objects.filter(
        platform=platform,
        contact_id=contact_id,
        body=body,
        is_outbound=True,
        sent_by__isnull=False,
        created_at__gte=timezone.now() - ECHO_DELAY,
    ).exists()


def _body(message) -> str:
    if message.get('text'):
        return str(message['text'])
    labels = {'image': 'Image', 'video': 'Vidéo', 'audio': 'Message vocal', 'file': 'Document'}
    parts = [
        f"[{labels.get(item.get('type'), 'Pièce jointe')}]"
        for item in message.get('attachments') or []
    ]
    return ' '.join(parts) or '[Message non pris en charge]'


def _sent_at(milliseconds):
    now = timezone.now()
    try:
        sent = datetime.fromtimestamp(int(milliseconds) / 1000, tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return now
    return min(sent, now)


def _contact_name(network, contact_id) -> str:
    """Known name if we have one, otherwise ask Meta. A missing name is not an error."""
    known = (
        SocialMessage.objects.filter(platform=network.platform, contact_id=contact_id)
        .exclude(contact_name='')
        .values_list('contact_name', flat=True)
        .first()
    )
    if known or not network.token:
        return known or ''
    query = urllib.parse.urlencode({'fields': network.profile_fields})
    request = urllib.request.Request(
        network.url(f'{contact_id}?{query}'),
        headers={'Authorization': f'Bearer {network.token}'},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            profile = json.load(response)
        full = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
        return str(full or profile.get('name') or profile.get('username') or '')[:150]
    except (OSError, ValueError, AttributeError):
        return ''


def send_reply(network: Network, contact_id: str, body: str, sender) -> SocialMessage:
    if not network.token:
        raise SocialError(f'{network.label} n’est pas encore configuré.')
    received = SocialMessage.objects.filter(
        platform=network.platform,
        contact_id=contact_id,
        is_outbound=False,
        sent_at__gte=timezone.now() - REPLY_WINDOW,
    )
    if not received.exists():
        raise SocialError(network.window_closed)

    data = {'recipient': {'id': contact_id}, 'message': {'text': body}}
    if network is MESSENGER:
        data['messaging_type'] = 'RESPONSE'
    request = urllib.request.Request(
        network.url('me/messages'),
        data=json.dumps(data).encode(),
        headers={
            'Authorization': f'Bearer {network.token}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    started = timezone.now()
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            message_id = json.load(response)['message_id']
    except urllib.error.HTTPError as error:
        raise SocialError(_explain(network, error)) from error
    except (OSError, ValueError, KeyError) as error:
        logger.exception('Could not send a %s reply', network.label)
        raise SocialError(f'Le message {network.label} n’a pas pu être envoyé.') from error

    # Meta's echo of this message may already have arrived.
    sent, _ = SocialMessage.objects.update_or_create(
        message_id=message_id,
        defaults={
            'platform': network.platform,
            'contact_id': contact_id,
            'contact_name': _contact_name(network, contact_id),
            'body': body,
            'is_outbound': True,
            'sent_by': sender,
            'sent_at': timezone.now(),
        },
    )
    # An echo under another id may have arrived before this reply was saved.
    early_echo = SocialMessage.objects.filter(
        platform=network.platform,
        contact_id=contact_id,
        body=body,
        is_outbound=True,
        sent_by__isnull=True,
        created_at__gte=started,
    ).first()
    if early_echo:
        early_echo.delete()
    return sent


def _explain(network, error) -> str:
    try:
        detail = json.load(error)['error']
        code, subcode = detail.get('code'), detail.get('error_subcode')
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        code = subcode = None
    logger.warning(
        '%s refused a reply: HTTP %s, code %s, subcode %s',
        network.label, error.code, code, subcode,
    )
    if subcode in OUTSIDE_WINDOW_SUBCODES:
        return network.window_closed
    if error.code == 401 or code == 190:
        return f'{network.label} refuse la connexion : le token a peut-être expiré.'
    return f'{network.label} a refusé le message.'
