"""Supplier workspace API, mounted under /api/crm/v2/."""

from django.utils import timezone
from rest_framework import status
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from crm import team
from crm.access import IsManager, member_for
from crm.models import Role, SupplierMember


def _name(user) -> str:
    return f'{user.first_name} {user.last_name}'.strip() or user.username


def member_payload(member) -> dict:
    return {
        'id': member.pk,
        'name': _name(member.user),
        'email': member.user.email,
        'role': member.role,
        'status': member.status,
    }


def invitation_payload(invitation) -> dict:
    return {
        'id': invitation.pk,
        'email': invitation.email,
        'expiresAt': invitation.expires_at,
    }


def _workspace(member):
    if member is None:
        return None
    return {
        'role': member.role,
        'supplier': {'id': member.supplier_id, 'name': member.supplier.company_name},
    }


class MeView(APIView):
    """Which workspace the account belongs to, if any."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        member = member_for(request.user)
        return Response(
            {
                'membership': _workspace(member),
                'isSalesRep': bool(member and member.role == Role.COMMERCIAL),
            }
        )


class TeamView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def get(self, request):
        supplier = request.crm_member.supplier
        # Managers who never opened the CRM have no membership row yet.
        for user in supplier.users.filter(is_active=True, supplier_membership__isnull=True):
            member_for(user)
        members = (
            SupplierMember.objects.filter(supplier=supplier)
            .select_related('user')
            .order_by('role', 'created_at', 'id')
        )
        # A manager row whose account was unlinked no longer gives any access.
        members = [
            m for m in members
            if m.role == Role.COMMERCIAL or m.user.supplier_id == supplier.pk
        ]
        pending = supplier.invitations.filter(
            accepted_at__isnull=True, revoked_at__isnull=True, expires_at__gt=timezone.now()
        )
        return Response(
            {
                'members': [member_payload(m) for m in members],
                'invitations': [invitation_payload(i) for i in pending],
            }
        )


class InvitationListView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def post(self, request):
        invitation = team.invite(
            request.crm_member, request.data.get('email'), request=request
        )
        return Response(invitation_payload(invitation), status=status.HTTP_201_CREATED)


class InvitationDetailView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def delete(self, request, pk):
        invitation = get_object_or_404(request.crm_member.supplier.invitations, pk=pk)
        if invitation.accepted_at is None and invitation.revoked_at is None:
            invitation.revoked_at = timezone.now()
            invitation.save(update_fields=['revoked_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MemberDetailView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def patch(self, request, pk):
        member = get_object_or_404(
            SupplierMember.objects.select_related('user'),
            pk=pk,
            supplier=request.crm_member.supplier,
        )
        team.set_status(
            request.crm_member, member, request.data.get('status'), request=request
        )
        return Response(member_payload(member))


class InvitationLookupView(APIView):
    """What an invitation link is for, before signing in. The token is the proof."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        invitation = team.find(request.data.get('token'))
        return Response(
            {'supplierName': invitation.supplier.company_name, 'email': invitation.email}
        )


class InvitationAcceptView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        member = team.accept(request.user, request.data.get('token'), request=request)
        return Response({'membership': _workspace(member)})
