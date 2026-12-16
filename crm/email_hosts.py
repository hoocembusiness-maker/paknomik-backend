"""Which servers a mailbox may talk to: never one inside our own network."""

import ipaddress
import re
import socket

from django.conf import settings
from rest_framework.exceptions import ValidationError


def check_host(host: str) -> str:
    """Refuse addresses that point inside our own network (server-side request forgery)."""
    host = (host or '').strip().lower()
    if not host or len(host) > 255 or not re.fullmatch(r'[a-z0-9.-]+', host):
        raise ValidationError({'error': 'Adresse de serveur invalide.'})
    if getattr(settings, 'CRM_EMAIL_ALLOW_PRIVATE_HOSTS', False):
        return host
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise ValidationError({'error': f'Le serveur « {host} » est introuvable.'})
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValidationError({'error': 'Cette adresse de serveur n’est pas autorisée.'})
    return host
