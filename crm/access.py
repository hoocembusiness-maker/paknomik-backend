"""The one place that decides what a member of a supplier workspace may see."""

from rest_framework.permissions import BasePermission

from crm.models import Role, SupplierMember

Status = SupplierMember.Status


def member_for(user):
    """The active membership of an account, or None.

    `User.supplier` stays the source of truth for managers: the Paknomik team sets
    and removes it, and the membership follows.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return None
    member = SupplierMember.objects.filter(user=user).select_related('supplier').first()
    if user.supplier_id:
        wanted = {'supplier_id': user.supplier_id, 'role': Role.MANAGER, 'status': Status.ACTIVE}
        if member is None:
            member, _ = SupplierMember.objects.get_or_create(user=user, defaults=wanted)
        if any(getattr(member, key) != value for key, value in wanted.items()):
            for key, value in wanted.items():
                setattr(member, key, value)
            member.save()
        return member
    if member and member.role == Role.COMMERCIAL and member.status == Status.ACTIVE:
        return member
    return None


def is_sales_rep(user) -> bool:
    """A representative: a membership without a supplier of their own."""
    if not user or not user.is_authenticated or user.supplier_id:
        return False
    return SupplierMember.objects.filter(
        user=user, role=Role.COMMERCIAL, status=Status.ACTIVE
    ).exists()


def visible(queryset, member, owner_field='owner_user'):
    """Restrict CRM rows: a manager sees the supplier's, a representative their own."""
    if member is None:
        return queryset.none()
    queryset = queryset.filter(supplier_id=member.supplier_id)
    if member.role == Role.MANAGER:
        return queryset
    return queryset.filter(**{owner_field: member.user_id})


class IsMember(BasePermission):
    message = {'error': 'Vous ne faites partie d’aucune équipe fournisseur.', 'code': 'no_member'}

    def has_permission(self, request, view):
        request.crm_member = member_for(request.user)
        return request.crm_member is not None


class IsManager(IsMember):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if request.crm_member.role != Role.MANAGER:
            self.message = {'error': 'Réservé au responsable.', 'code': 'manager_only'}
            return False
        return True
