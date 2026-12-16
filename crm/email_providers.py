"""Finding the servers of a mailbox from its address, so a supplier never types them.

Order: known providers, then what the domain publishes about itself (autoconfig), then the
Mozilla Thunderbird database, then a few likely host names. Every host goes through
`check_host` before anything connects to it.
"""

import re
import socket
import urllib.error
import urllib.request

from crm.email_hosts import check_host

IMAP = 'imap'
SMTP = 'smtp'

#: key → name, domains, servers, and help to get the password the site must be given.
PROVIDERS = {
    'gmail': {
        'name': 'Gmail',
        'domains': ['gmail.com', 'googlemail.com'],
        'imap': [('imap.gmail.com', 993, True)],
        'smtp': [('smtp.gmail.com', 465, 'ssl'), ('smtp.gmail.com', 587, 'starttls')],
        'help': {
            'url': 'https://myaccount.google.com/apppasswords',
            'button': 'Ouvrir la page des mots de passe d’application Google',
            'steps': [
                'Activez d’abord la validation en deux étapes de votre compte Google.',
                'Ouvrez la page « Mots de passe d’application » avec le bouton ci-dessous.',
                'Créez un mot de passe nommé « Paknomik » et copiez les 16 lettres affichées.',
                'Collez-le ci-dessous, sans les espaces.',
            ],
        },
    },
    'outlook': {
        'name': 'Outlook / Hotmail',
        'domains': [
            'outlook.com', 'outlook.fr', 'hotmail.com', 'hotmail.fr', 'live.com', 'live.fr', 'msn.com',
        ],
        'imap': [('outlook.office365.com', 993, True)],
        'smtp': [('smtp.office365.com', 587, 'starttls')],
        'help': {
            'url': 'https://account.microsoft.com/security',
            'button': 'Ouvrir la sécurité de votre compte Microsoft',
            'steps': [
                'Activez la vérification en deux étapes de votre compte Microsoft.',
                'Dans « Options de sécurité avancées », créez un « mot de passe d’application ».',
                'Copiez-le et collez-le ci-dessous.',
                'Si votre messagerie est un compte professionnel Microsoft 365, c’est votre administrateur '
                'qui doit autoriser cette connexion.',
            ],
        },
    },
    'yahoo': {
        'name': 'Yahoo',
        'domains': ['yahoo.com', 'yahoo.fr', 'ymail.com'],
        'imap': [('imap.mail.yahoo.com', 993, True)],
        'smtp': [('smtp.mail.yahoo.com', 465, 'ssl'), ('smtp.mail.yahoo.com', 587, 'starttls')],
        'help': {
            'url': 'https://login.yahoo.com/account/security',
            'button': 'Ouvrir la sécurité de votre compte Yahoo',
            'steps': [
                'Ouvrez la page de sécurité de votre compte Yahoo avec le bouton ci-dessous.',
                'Choisissez « Générer un mot de passe d’application » et nommez-le « Paknomik ».',
                'Copiez-le et collez-le ci-dessous.',
            ],
        },
    },
    'zoho': {
        'name': 'Zoho Mail',
        'domains': ['zoho.com', 'zohomail.com', 'zoho.eu'],
        'imap': [('imap.zoho.com', 993, True), ('imap.zoho.eu', 993, True)],
        'smtp': [('smtp.zoho.com', 465, 'ssl'), ('smtp.zoho.eu', 465, 'ssl')],
        'help': {
            'url': 'https://accounts.zoho.com/home#security/app_password',
            'button': 'Ouvrir les mots de passe d’application Zoho',
            'steps': [
                'Ouvrez « Mots de passe d’application » dans la sécurité de votre compte Zoho.',
                'Créez-en un nommé « Paknomik », copiez-le et collez-le ci-dessous.',
            ],
        },
    },
    'icloud': {
        'name': 'iCloud',
        'domains': ['icloud.com', 'me.com', 'mac.com'],
        'imap': [('imap.mail.me.com', 993, True)],
        'smtp': [('smtp.mail.me.com', 587, 'starttls')],
        'help': {
            'url': 'https://account.apple.com/account/manage',
            'button': 'Ouvrir votre compte Apple',
            'steps': [
                'Ouvrez votre compte Apple avec le bouton ci-dessous.',
                'Dans « Connexion et sécurité », créez un « mot de passe pour app » nommé « Paknomik ».',
                'Copiez-le et collez-le ci-dessous.',
            ],
        },
    },
    'spacemail': {
        'name': 'SpaceMail',
        'domains': ['spacemail.com'],
        'imap': [('mail.spacemail.com', 993, True)],
        'smtp': [('mail.spacemail.com', 465, 'ssl')],
        'help': {
            'url': '',
            'button': '',
            'steps': ['Utilisez le mot de passe de cette boîte e-mail, celui de votre messagerie SpaceMail.'],
        },
    },
}

PROVIDERS['ovh'] = {
    'name': 'OVH',
    'domains': [],
    'imap': [('ssl0.ovh.net', 993, True)],
    'smtp': [('ssl0.ovh.net', 465, 'ssl')],
    'help': {
        'url': 'https://www.ovh.com/manager/',
        'button': 'Ouvrir votre espace OVH',
        'steps': [
            'Utilisez le mot de passe de cette adresse e-mail (celui défini dans votre espace OVH).',
            'Si vous l’avez oublié, vous pouvez le changer dans votre espace OVH, rubrique « E-mails ».',
        ],
    },
}
PROVIDERS['privateemail'] = {
    'name': 'Namecheap Private Email',
    'domains': [],
    'imap': [('mail.privateemail.com', 993, True)],
    'smtp': [('mail.privateemail.com', 465, 'ssl')],
    'help': {
        'url': '',
        'button': '',
        'steps': ['Utilisez le mot de passe de cette boîte e-mail.'],
    },
}

#: What the mail servers of a domain are called → who runs them. Longest suffix wins.
MX_SUFFIXES = {
    'aspmx.l.google.com': 'gmail',
    'googlemail.com': 'gmail',
    'google.com': 'gmail',
    'mail.protection.outlook.com': 'outlook',
    'mx.ovh.net': 'ovh',
    'mail.ovh.net': 'ovh',
    'zoho.com': 'zoho',
    'zoho.eu': 'zoho_eu',
    'spacemail.com': 'spacemail',
    'privateemail.com': 'privateemail',
    'registrar-servers.com': 'privateemail',
    'yahoodns.net': 'yahoo',
}

PROVIDERS['zoho_eu'] = {
    **PROVIDERS['zoho'],
    'imap': [('imap.zoho.eu', 993, True)],
    'smtp': [('smtp.zoho.eu', 465, 'ssl')],
}

DOMAIN_TO_PROVIDER = {d: key for key, p in PROVIDERS.items() for d in p['domains']}

GENERIC_HELP = {
    'name': '',
    'url': '',
    'button': '',
    'steps': [
        'Utilisez le mot de passe de cette boîte e-mail.',
        'Si votre messagerie demande un « mot de passe d’application » (fréquent avec la validation en '
        'deux étapes), créez-en un depuis la sécurité de votre compte et utilisez-le ici.',
    ],
}


MX_TIMEOUT = 2.0
MX_LIFETIME = 3.0


def _mx_lookup(domain: str) -> list[str]:
    """Mail server names of a domain, best first. Empty if dnspython is missing or DNS fails."""
    try:
        import dns.resolver
    except ImportError:
        return []
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = MX_TIMEOUT
        resolver.lifetime = MX_LIFETIME
        answers = sorted(resolver.resolve(domain, 'MX'), key=lambda r: r.preference)
        return [str(r.exchange).rstrip('.').lower() for r in answers[:5]]
    except Exception:  # noqa: BLE001 - no answer, timeout, bad domain: all mean "unknown"
        return []


def mx_provider(domain: str):
    """The provider that runs this domain's mail, judged by its MX records, or None."""
    suffixes = sorted(MX_SUFFIXES, key=len, reverse=True)
    for host in _cached_mx(domain):
        for suffix in suffixes:
            if host == suffix or host.endswith('.' + suffix):
                return MX_SUFFIXES[suffix]
    return None


def _cached_mx(domain: str) -> list[str]:
    from django.core.cache import cache

    key = f'crm-mx:{domain}'
    hosts = cache.get(key)
    if hosts is None:
        hosts = _mx_lookup(domain)
        cache.set(key, hosts, 3600 if hosts else 300)
    return hosts


def domain_of(address: str) -> str:
    return (address or '').rsplit('@', 1)[-1].strip().lower()


def provider_for(address: str):
    key = DOMAIN_TO_PROVIDER.get(domain_of(address))
    return (key, PROVIDERS[key]) if key else (None, None)


def help_for(address: str, key: str | None = None, lookup_mx: bool = False) -> dict:
    """The help text for an address. `key` says which provider was already found."""
    if key is None:
        key, _ = provider_for(address)
    if key is None and lookup_mx:
        key = mx_provider(domain_of(address))
    provider = PROVIDERS.get(key)
    if not provider:
        return {'provider': None, **GENERIC_HELP}
    return {'provider': provider['name'], **provider['help']}


# ── What the domain says about itself ───────────────────────────────────────


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http_get(url: str):
    """A small, public HTTPS page, or None. No redirects, no internal addresses."""
    host = re.sub(r'^https://([^/]+)/.*$', r'\1', url)
    try:
        check_host(host)
        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(url, headers={'User-Agent': 'Paknomik'})
        with opener.open(request, timeout=4) as response:
            if response.status != 200:
                return None
            return response.read(65536).decode('utf-8', 'replace')
    except Exception:  # noqa: BLE001 - a missing page is the normal case
        return None


def _block(xml: str, tag: str, kind: str):
    match = re.search(rf'<{tag}\s+type="{kind}"[^>]*>(.*?)</{tag}>', xml, re.S | re.I)
    return match.group(1) if match else None


def _field(block: str, name: str):
    match = re.search(rf'<{name}>\s*([^<\s]+)\s*</{name}>', block, re.I)
    return match.group(1) if match else None


def parse_autoconfig(xml: str, address: str):
    """Read the first IMAP and SMTP servers of a Thunderbird-style autoconfig file."""
    if not xml:
        return None
    local, _, domain = address.partition('@')

    def fill(value):
        return (
            (value or '')
            .replace('%EMAILDOMAIN%', domain)
            .replace('%EMAILLOCALPART%', local)
            .replace('%EMAILADDRESS%', address)
        )

    found = {IMAP: [], SMTP: []}
    for kind, tag in ((IMAP, 'incomingServer'), (SMTP, 'outgoingServer')):
        block = _block(xml, tag, kind)
        if not block:
            continue
        host = fill(_field(block, 'hostname'))
        port = _field(block, 'port')
        socket_type = (_field(block, 'socketType') or '').upper()
        if not host or not (port or '').isdigit() or socket_type not in ('SSL', 'STARTTLS'):
            continue
        if kind == IMAP:
            if socket_type == 'SSL' or socket_type == 'STARTTLS':
                found[IMAP].append((host.lower(), int(port), socket_type == 'SSL'))
        else:
            found[SMTP].append((host.lower(), int(port), 'ssl' if socket_type == 'SSL' else 'starttls'))
    return found if found[IMAP] and found[SMTP] else None


def _resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, None)
        return True
    except OSError:
        return False


def _guesses(domain: str):
    hosts = [h for h in (f'imap.{domain}', f'mail.{domain}', domain) if _resolves(h)]
    smtp_hosts = [h for h in (f'smtp.{domain}', f'mail.{domain}', domain) if _resolves(h)]
    return {
        IMAP: [(h, 993, True) for h in hosts],
        SMTP: [(h, port, mode) for h in smtp_hosts for port, mode in ((465, 'ssl'), (587, 'starttls'))],
    }


def candidates(address: str) -> dict:
    """Server settings to try, best first. Returns {'provider', 'imap', 'smtp'}."""
    key, provider = provider_for(address)
    if provider:
        return {
            'provider': provider['name'],
            'provider_key': key,
            IMAP: list(provider[IMAP]),
            SMTP: list(provider[SMTP]),
        }
    domain = domain_of(address)
    for url in (
        f'https://autoconfig.{domain}/mail/config-v1.1.xml?emailaddress={address}',
        f'https://{domain}/.well-known/autoconfig/mail/config-v1.1.xml?emailaddress={address}',
        f'https://autoconfig.thunderbird.net/v1.1/{domain}',
    ):
        parsed = parse_autoconfig(_http_get(url), address)
        if parsed:
            return {'provider': None, 'provider_key': None, **parsed}
    # Whoever runs the domain's mail, when its own name does not say so (Google Workspace, OVH…).
    hosted = mx_provider(domain)
    if hosted:
        provider = PROVIDERS[hosted]
        return {
            'provider': provider['name'],
            'provider_key': hosted,
            IMAP: list(provider[IMAP]),
            SMTP: list(provider[SMTP]),
        }
    return {'provider': None, 'provider_key': None, **_guesses(domain)}
