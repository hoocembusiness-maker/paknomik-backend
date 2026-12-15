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

    class Kind(models.TextChoices):
        DIRECT = 'direct', 'Message'
        RFQ = 'rfq', 'Demande de devis'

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
    #: 'direct:<buyer id>' or 'rfq:<request id>'. Unique per supplier.
    source_key = models.CharField(max_length=40)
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
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['recipient', 'read_at'], name='crm_notif_unread_idx')]

    def __str__(self):
        return f'{self.kind} → {self.recipient_id}'
