"""Index of conversations.

The source tables (Message, SupportMessage, ContactMessage, ServiceRequestMessage...)
stay the source of truth. The Hub keeps who, when, a short preview and a pointer.
"""

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone


class Conversation(models.Model):
    class Channel(models.TextChoices):
        INTERNAL = 'internal', 'Paknomik'
        EMAIL = 'email', 'E-mail'
        WHATSAPP = 'whatsapp', 'WhatsApp'
        MESSENGER = 'messenger', 'Messenger'
        INSTAGRAM = 'instagram', 'Instagram'

    class Source(models.TextChoices):
        SUPPORT = 'support', 'Support technique'
        CONTACT_FORM = 'contact_form', 'Formulaire de contact'
        DIRECT = 'direct', 'Message acheteur / fournisseur'
        SERVICE_REQUEST = 'service_request', 'Demande de service'
        RFQ = 'rfq', 'Devis boutique'
        QUOTE = 'quote', 'Devis marché'
        ORDER = 'order', 'Commande'
        PAKMEDIA_THREAD = 'pakmedia_thread', 'Message privé PakMedia'
        PAKMEDIA_QUESTION = 'pakmedia_question', 'Question PakMedia'
        FOLLOW = 'follow', 'Suivi et favoris'
        EMAIL = 'email', 'E-mail'
        WHATSAPP = 'whatsapp', 'WhatsApp'
        MESSENGER = 'messenger', 'Messenger'
        INSTAGRAM = 'instagram', 'Instagram'

    class Status(models.TextChoices):
        OPEN = 'open', 'Ouverte'
        PENDING = 'pending', 'En attente'
        CLOSED = 'closed', 'Clôturée'

    class Priority(models.TextChoices):
        NORMAL = 'normal', 'Normale'
        HIGH = 'high', 'Haute'

    #: Exchanges Paknomik is not a party to. Their text needs `communications.read_private`.
    PRIVATE_SOURCES = frozenset({Source.DIRECT, Source.PAKMEDIA_THREAD})
    #: Staff can answer these from the Hub.
    REPLY_SOURCES = frozenset(
        {
            Source.SUPPORT,
            Source.SERVICE_REQUEST,
            Source.EMAIL,
            Source.WHATSAPP,
            Source.MESSENGER,
            Source.INSTAGRAM,
        }
    )
    #: Their source only knows open / closed; the Hub writes the change back.
    MIRRORED_STATUS_SOURCES = frozenset({Source.SUPPORT, Source.CONTACT_FORM})
    #: No status of their own: the Hub's status is the only one.
    HUB_STATUS_SOURCES = frozenset(
        {
            Source.DIRECT,
            Source.PAKMEDIA_THREAD,
            Source.PAKMEDIA_QUESTION,
            Source.FOLLOW,
            Source.EMAIL,
            Source.WHATSAPP,
            Source.MESSENGER,
            Source.INSTAGRAM,
        }
    )

    channel = models.CharField(max_length=16, choices=Channel.choices, default=Channel.INTERNAL)
    source_type = models.CharField(max_length=24, choices=Source.choices)
    thread_key = models.CharField(max_length=80, unique=True)
    contact_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_conversations',
    )
    supplier = models.ForeignKey(
        'user.Supplier',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_conversations',
    )
    contact_label = models.CharField(max_length=255, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_assigned_conversations',
    )
    last_message_at = models.DateTimeField(default=timezone.now)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_message_at', '-id']
        indexes = [
            models.Index(fields=['status', '-last_message_at'], name='hub_conv_status_idx'),
            models.Index(fields=['source_type', '-last_message_at'], name='hub_conv_source_idx'),
            models.Index(fields=['assigned_to', 'status'], name='hub_conv_assignee_idx'),
        ]

    def __str__(self):
        return f'{self.get_source_type_display()} — {self.contact_label or self.thread_key}'

    @property
    def is_private(self) -> bool:
        return self.source_type in self.PRIVATE_SOURCES

    @property
    def allowed_statuses(self) -> list[str]:
        """Empty when the status belongs to a business workflow (order, quote...)."""
        if self.source_type in self.HUB_STATUS_SOURCES:
            return list(self.Status.values)
        if self.source_type in self.MIRRORED_STATUS_SOURCES:
            return [self.Status.OPEN, self.Status.CLOSED]
        return []


class HubEntry(models.Model):
    """One item in a conversation timeline."""

    class Kind(models.TextChoices):
        MESSAGE = 'message', 'Message'
        ACTIVITY = 'activity', 'Activité'
        NOTE = 'note', 'Note interne'

    class Direction(models.TextChoices):
        INBOUND = 'inbound', 'Du contact'
        OUTBOUND = 'outbound', 'Vers le contact'
        INTERNAL = 'internal', 'Équipe Paknomik'

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='entries')
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.MESSAGE)
    direction = models.CharField(max_length=10, choices=Direction.choices)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_entries',
    )
    preview = models.CharField(max_length=200, blank=True)
    source_content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, related_name='hub_entries'
    )
    source_object_id = models.PositiveBigIntegerField()
    source = GenericForeignKey('source_content_type', 'source_object_id')
    occurred_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['occurred_at', 'id']
        verbose_name_plural = 'Hub entries'
        indexes = [
            models.Index(fields=['conversation', 'occurred_at'], name='hub_entry_timeline_idx')
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['source_content_type', 'source_object_id', 'kind'],
                name='hub_entry_unique_source',
            )
        ]

    def __str__(self):
        return f'{self.kind} in conversation {self.conversation_id}'


class EmailMessage(models.Model):
    """A mail copied from the SpaceMail inbox. Attachments stay in the mailbox."""

    message_id = models.CharField(max_length=255, unique=True)
    thread_key = models.CharField(max_length=80, db_index=True)
    from_name = models.CharField(max_length=150, blank=True)
    from_address = models.CharField(max_length=254, blank=True)
    to_addresses = models.CharField(max_length=1000, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)
    attachment_names = models.JSONField(default=list, blank=True)
    is_outbound = models.BooleanField(default=False)
    #: Set when the reply was written in the Hub.
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_sent_emails',
    )
    sent_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sent_at', 'id']

    def __str__(self):
        return f'{self.from_address}: {self.subject}'


class WhatsAppMessage(models.Model):
    """A message received from or sent to a WhatsApp number."""

    message_id = models.CharField(max_length=255, unique=True)
    contact_number = models.CharField(max_length=20, db_index=True)
    contact_name = models.CharField(max_length=150, blank=True)
    body = models.TextField(blank=True)
    is_outbound = models.BooleanField(default=False)
    #: WhatsApp reported that it could not deliver this reply.
    failed = models.BooleanField(default=False)
    #: Set when the message carries a photo or a file.
    media_id = models.CharField(max_length=100, blank=True)
    media_type = models.CharField(max_length=100, blank=True)
    media_name = models.CharField(max_length=255, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_sent_whatsapp_messages',
    )
    sent_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sent_at', 'id']

    def __str__(self):
        return f'WhatsApp +{self.contact_number} ({self.pk})'


class WhatsAppFile(models.Model):
    """Content of a photo or file, kept in the database: it must never have a public URL."""

    message = models.OneToOneField(
        WhatsAppMessage, on_delete=models.CASCADE, related_name='file'
    )
    data = models.BinaryField()

    def __str__(self):
        return f'WhatsApp file of message {self.message_id}'


class SocialMessage(models.Model):
    """A private message exchanged on Messenger or Instagram."""

    class Platform(models.TextChoices):
        MESSENGER = 'messenger', 'Messenger'
        INSTAGRAM = 'instagram', 'Instagram'

    platform = models.CharField(max_length=16, choices=Platform.choices)
    message_id = models.CharField(max_length=255, unique=True)
    contact_id = models.CharField(max_length=40)
    contact_name = models.CharField(max_length=150, blank=True)
    body = models.TextField(blank=True)
    is_outbound = models.BooleanField(default=False)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hub_sent_social_messages',
    )
    sent_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sent_at', 'id']
        indexes = [models.Index(fields=['platform', 'contact_id'], name='hub_social_contact_idx')]

    def __str__(self):
        return f'{self.get_platform_display()} message {self.pk}'


class InternalNote(models.Model):
    """Staff-only note. Never shown to buyers or suppliers."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='notes')
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='hub_notes'
    )
    body = models.TextField(max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'Note {self.pk} on conversation {self.conversation_id}'


class ConversationLink(models.Model):
    """A business record a conversation is about."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='links')
    target_content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, related_name='hub_links'
    )
    target_object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey('target_content_type', 'target_object_id')
    label = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(
                fields=['conversation', 'target_content_type', 'target_object_id'],
                name='hub_link_unique_target',
            )
        ]

    def __str__(self):
        return self.label or f'Link {self.pk}'


class ConversationRead(models.Model):
    """Per staff member. Never touches the participants' own read flags."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='reads')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='hub_reads'
    )
    last_read_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['conversation', 'user'], name='hub_read_unique_user')
        ]

    def __str__(self):
        return f'User {self.user_id} read conversation {self.conversation_id}'
