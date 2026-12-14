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
