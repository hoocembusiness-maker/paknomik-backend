from rest_framework.permissions import BasePermission, IsAuthenticated

from user import rbac


class CanReadHub(BasePermission):
    """Staff account holding `communications.read`."""

    message = {
        'error': "Vous n'avez pas la permission requise pour cette action.",
        'code': 'permission_denied',
        'requiredPermission': rbac.COMMUNICATIONS_READ,
    }

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user.is_active
            and user.is_staff
            and rbac.has_permission(user, rbac.COMMUNICATIONS_READ)
        )


HUB_PERMISSIONS = [IsAuthenticated, CanReadHub]


def can_read_private(user) -> bool:
    return rbac.has_permission(user, rbac.COMMUNICATIONS_READ_PRIVATE)


def can_manage(user) -> bool:
    return rbac.has_permission(user, rbac.COMMUNICATIONS_MANAGE)


def can_reply(conversation, user) -> bool:
    if conversation.source_type not in conversation.REPLY_SOURCES:
        return False
    if not rbac.has_permission(user, rbac.COMMUNICATIONS_REPLY):
        return False
    if conversation.source_type == conversation.Source.SUPPORT:
        return rbac.has_permission(user, rbac.SUPPORT_MANAGE)
    return True
