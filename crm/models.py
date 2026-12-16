"""Who works in a supplier's CRM workspace.

Managers are the accounts linked to the supplier (`User.supplier`): the existing
supplier routes trust that link. A sales representative has a membership only, so
those routes refuse the account and nothing outside the CRM opens to it.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Role(models.TextChoices):
    MANAGER = 'manager', 'Responsable'
    COMMERCIAL = 'commercial', 'Commercial'


class SupplierMember(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Actif'
        DISABLED = 'disabled', 'Désactivé'

    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='members'
    )
    #: One workspace per account.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='supplier_membership',
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supplier_members_invited',
    )
    #: "Warn me by e-mail" for inbox alerts. Off until the person turns it on.
    notify_email = models.BooleanField(default=False)
    #: When the last alert e-mail was sent to this person (to group bursts).
    last_digest_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.user_id} @ {self.supplier_id} ({self.role})'

    @property
    def is_manager(self) -> bool:
        return self.role == Role.MANAGER


class SupplierInvitation(models.Model):
    """An e-mail invitation to join as sales representative. Only a hash is stored."""

    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='invitations'
    )
    email = models.EmailField()
    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supplier_invitations_sent',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['supplier', 'email'],
                condition=Q(accepted_at__isnull=True, revoked_at__isnull=True),
                name='crm_one_open_invitation',
            )
        ]

    def __str__(self):
        return f'{self.email} → {self.supplier_id}'

    @property
    def is_open(self) -> bool:
        return (
            self.accepted_at is None
            and self.revoked_at is None
            and self.expires_at > timezone.now()
        )


class Conversation(models.Model):
    """One exchange with a customer, as the supplier's team sees it in the inbox.

    Lot A only indexes what Paknomik already stores (buyer messages and quote
    requests): the text stays in its own table. Channel conversations (e-mail,
    WhatsApp, Messenger, Instagram) will carry their own messages later.
    """

    class Channel(models.TextChoices):
        PAKNOMIK = 'paknomik', 'Paknomik'
        EMAIL = 'email', 'E-mail'

    class Kind(models.TextChoices):
        DIRECT = 'direct', 'Message'
        RFQ = 'rfq', 'Demande de devis'
        EMAIL = 'email', 'E-mail'

    class Status(models.TextChoices):
        OPEN = 'open', 'Ouverte'
        PENDING = 'pending', 'En attente'
        RESOLVED = 'resolved', 'Résolue'
        ARCHIVED = 'archived', 'Archivée'

    class Priority(models.TextChoices):
        NORMAL = 'normal', 'Normale'
        HIGH = 'high', 'Haute'

    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='inbox_conversations'
    )
    channel = models.CharField(max_length=16, choices=Channel.choices, default=Channel.PAKNOMIK)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    #: 'direct:<buyer id>', 'rfq:<request id>' or 'email:<account id>:<thread>'. Unique per supplier.
    source_key = models.CharField(max_length=120)
    #: E-mail conversations only (lot B): the mailbox they came through and the other person.
    channel_account = models.ForeignKey(
        'crm.ChannelAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='conversations',
    )
    subject = models.CharField(max_length=255, blank=True)
    contact_name = models.CharField(max_length=160, blank=True)
    contact_address = models.CharField(max_length=254, blank=True)
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inbox_conversations',
    )
    rfq = models.ForeignKey(
        'user.RFQRequest',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inbox_conversations',
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inbox_assigned',
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=16, choices=Priority.choices, default=Priority.NORMAL)
    last_message_at = models.DateTimeField(default=timezone.now)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    #: Quote requests carry no read flag of their own.
    seen_at = models.DateTimeField(null=True, blank=True)
    last_reminded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_message_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['supplier', 'source_key'], name='crm_one_conversation_per_source'
            )
        ]
        indexes = [
            models.Index(fields=['supplier', 'status', '-last_message_at'], name='crm_conv_status_idx'),
            models.Index(fields=['supplier', 'assigned_to'], name='crm_conv_assignee_idx'),
        ]

    def __str__(self):
        return f'{self.source_key} @ {self.supplier_id}'


class InternalNote(models.Model):
    """Team-only text. Never read by anything that sends to a customer."""

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name='notes'
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='inbox_notes',
    )
    body = models.TextField(max_length=5000)
    mentions = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name='inbox_mentions'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'Note {self.pk} on {self.conversation_id}'


class AssignmentChange(models.Model):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name='assignments'
    )
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+'
    )
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+'
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.conversation_id}: {self.from_user_id} → {self.to_user_id}'


class Notification(models.Model):
    class Kind(models.TextChoices):
        NEW_MESSAGE = 'new_message', 'Nouveau message'
        NEW_RFQ = 'new_rfq', 'Nouvelle demande de devis'
        ASSIGNED = 'assigned', 'Conversation attribuée'
        MENTION = 'mention', 'Mention'
        UNANSWERED = 'unanswered', 'Conversation sans réponse'
        SYNC_FAILED = 'sync_failed', 'Échec de synchronisation'

    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='inbox_notifications'
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='inbox_notifications'
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, null=True, blank=True, related_name='notifications'
    )
    text = models.CharField(max_length=255)
    read_at = models.DateTimeField(null=True, blank=True)
    #: Set once the alert has gone out by e-mail (never sent twice).
    emailed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['recipient', 'read_at'], name='crm_notif_unread_idx')]

    def __str__(self):
        return f'{self.kind} → {self.recipient_id}'


def private_storage():
    """Attachments are never served from a public URL: only through a checked route."""
    import os

    from django.core.files.storage import FileSystemStorage

    class PrivateStorage(FileSystemStorage):
        @property
        def base_location(self):
            return getattr(settings, 'CRM_PRIVATE_ROOT', None) or f'{settings.MEDIA_ROOT}_private'

        @property
        def location(self):
            return os.path.abspath(self.base_location)

        def url(self, name):
            raise ValueError('Private files have no public address.')

    return PrivateStorage()


class ChannelAccount(models.Model):
    """A supplier's own mailbox, connected with an application password (lot B)."""

    class Status(models.TextChoices):
        CONNECTED = 'connected', 'Connecté'
        ERROR = 'error', 'Erreur'
        DISABLED = 'disabled', 'Déconnecté'

    class Security(models.TextChoices):
        SSL = 'ssl', 'SSL'
        STARTTLS = 'starttls', 'STARTTLS'

    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='channel_accounts'
    )
    channel = models.CharField(max_length=16, default='email')
    label = models.CharField(max_length=80, blank=True)
    address = models.EmailField()
    username = models.CharField(max_length=254)
    #: Fernet-encrypted application password. Never returned by any route.
    password_enc = models.TextField(blank=True)
    imap_host = models.CharField(max_length=255)
    imap_port = models.PositiveIntegerField(default=993)
    imap_ssl = models.BooleanField(default=True)
    smtp_host = models.CharField(max_length=255)
    smtp_port = models.PositiveIntegerField(default=465)
    smtp_security = models.CharField(max_length=10, choices=Security.choices, default=Security.SSL)
    signature = models.TextField(max_length=1000, blank=True)
    #: Empty = the company's mailbox. Otherwise new conversations go to this person.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.CONNECTED)
    last_uid = models.BigIntegerField(default=0)
    uidvalidity = models.BigIntegerField(null=True, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(fields=['supplier', 'address'], name='crm_one_account_per_address')
        ]

    def __str__(self):
        return f'{self.address} @ {self.supplier_id}'


class ChannelMessage(models.Model):
    """One e-mail, in or out. The text lives here, not in the Paknomik message table."""

    class Direction(models.TextChoices):
        IN = 'in', 'Reçu'
        OUT = 'out', 'Envoyé'

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name='channel_messages'
    )
    account = models.ForeignKey(
        ChannelAccount, on_delete=models.CASCADE, related_name='messages'
    )
    direction = models.CharField(max_length=3, choices=Direction.choices)
    message_id = models.CharField(max_length=255)
    in_reply_to = models.CharField(max_length=255, blank=True)
    references = models.TextField(blank=True)
    from_name = models.CharField(max_length=160, blank=True)
    from_address = models.CharField(max_length=254, blank=True)
    to_address = models.CharField(max_length=254, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)
    sent_at = models.DateTimeField()
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sent_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['account', 'message_id'], name='crm_one_mail_per_id')
        ]

    def __str__(self):
        return f'{self.direction} {self.message_id}'


class ChannelAttachment(models.Model):
    message = models.ForeignKey(
        ChannelMessage, on_delete=models.CASCADE, related_name='attachments'
    )
    filename = models.CharField(max_length=160)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    file = models.FileField(storage=private_storage, upload_to='crm/%Y/%m')

    def __str__(self):
        return self.filename
