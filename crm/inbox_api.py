"""Inbox routes, mounted under /api/crm/v2/inbox/."""

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from crm import inbox
from crm.access import IsManager, IsMember
from crm.models import Conversation, Notification, Role

PAGE = 100


def _summary(conversation, unread) -> dict:
    return {
        'id': conversation.pk,
        'channel': conversation.channel,
        'kind': conversation.kind,
        'title': inbox.title_of(conversation),
        'customer': inbox.customer_name(conversation),
        'preview': inbox.last_preview(conversation),
        'status': conversation.status,
        'priority': conversation.priority,
        'unread': unread,
        'assignedTo': (
            {'id': conversation.assigned_to_id, 'name': inbox.person_name(conversation.assigned_to)}
            if conversation.assigned_to_id
            else None
        ),
        'lastMessageAt': conversation.last_message_at,
        'createdAt': conversation.created_at,
        'updatedAt': conversation.updated_at,
    }


def _detail(conversation, member, request) -> dict:
    unread = inbox.unread_counts([conversation])[conversation.pk]
    data = _summary(conversation, unread)
    data.update(
        {
            'entries': inbox.timeline(conversation, request.user),
            'customerCard': inbox.customer_card(conversation),
            'canReply': inbox.can_reply(conversation),
            'canAssign': member.role == Role.MANAGER,
        }
    )
    return data


class InboxListView(APIView):
    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request):
        member = request.crm_member
        inbox.sync_supplier(member.supplier)
        base = inbox.conversations_for(member).select_related('buyer', 'rfq', 'assigned_to')
        counts = {
            row['status']: row['n']
            for row in base.values('status').annotate(n=Count('id'))
        }

        queryset = base
        params = request.query_params
        wanted = params.get('status') or 'active'
        if wanted == 'active':
            queryset = queryset.exclude(status=Conversation.Status.ARCHIVED)
        elif wanted != 'all':
            queryset = queryset.filter(status=wanted)
        if params.get('channel'):
            queryset = queryset.filter(channel=params['channel'])
        if params.get('kind'):
            queryset = queryset.filter(kind=params['kind'])
        assigned = params.get('assigned')
        if assigned == 'me':
            queryset = queryset.filter(assigned_to=request.user)
        elif assigned == 'none':
            queryset = queryset.filter(assigned_to__isnull=True)
        elif assigned and assigned.isdigit():
            queryset = queryset.filter(assigned_to_id=int(assigned))

        search = (params.get('search') or '').strip()
        if search:
            from user.models import Message

            # Names and subjects only: a masked address must not be findable.
            by_text = Message.objects.filter(
                supplier=member.supplier, content__icontains=search
            ).values('buyer_id')
            queryset = queryset.filter(
                Q(buyer__first_name__icontains=search)
                | Q(buyer__last_name__icontains=search)
                | Q(buyer__company_name__icontains=search)
                | Q(rfq__title__icontains=search)
                | Q(rfq__name__icontains=search)
                | Q(rfq__message__icontains=search)
                | Q(kind=Conversation.Kind.DIRECT, buyer_id__in=by_text)
            )

        rows = list(queryset[:PAGE])
        unread = inbox.unread_counts(rows) if rows else {}
        results = [_summary(c, unread[c.pk]) for c in rows]
        if params.get('unread') == '1':
            results = [r for r in results if r['unread']]
        return Response(
            {
                'results': results,
                'counts': counts,
                'unreadTotal': sum(unread.values()),
                'team': inbox.team_payload(member.supplier) if member.role == Role.MANAGER else [],
            }
        )


class InboxDetailView(APIView):
    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request, pk):
        member = request.crm_member
        conversation = inbox.get_conversation(member, pk)
        inbox.mark_read(conversation, member)
        return Response(_detail(conversation, member, request))

    def patch(self, request, pk):
        member = request.crm_member
        conversation = inbox.get_conversation(member, pk)
        inbox.update_fields(
            conversation, status=request.data.get('status'), priority=request.data.get('priority')
        )
        return Response(_detail(conversation, member, request))


class InboxReplyView(APIView):
    permission_classes = [IsAuthenticated, IsMember]

    def post(self, request, pk):
        member = request.crm_member
        conversation = inbox.get_conversation(member, pk)
        content = (request.data.get('content') or '').strip()
        if not content:
            return Response(
                {'error': 'Le message ne peut pas être vide.'}, status=status.HTTP_400_BAD_REQUEST
            )
        if len(content) > 5000:
            return Response(
                {'error': 'Le message est trop long.'}, status=status.HTTP_400_BAD_REQUEST
            )
        inbox.send_reply(conversation, request.user, content)
        conversation.refresh_from_db()
        inbox.refresh_direct(conversation)
        return Response(_detail(conversation, member, request), status=status.HTTP_201_CREATED)


class InboxAssignView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def post(self, request, pk):
        member = request.crm_member
        conversation = inbox.get_conversation(member, pk)
        raw = request.data.get('userId')
        user_id = None if raw in (None, '') else raw
        if user_id is not None:
            try:
                user_id = int(user_id)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'Membre invalide.'}, status=status.HTTP_400_BAD_REQUEST
                )
        inbox.assign(conversation, member, user_id, request=request)
        return Response(_detail(conversation, member, request))


class InboxNoteView(APIView):
    permission_classes = [IsAuthenticated, IsMember]

    def post(self, request, pk):
        member = request.crm_member
        conversation = inbox.get_conversation(member, pk)
        mentions = request.data.get('mentions') or []
        if not isinstance(mentions, list) or not all(isinstance(m, int) for m in mentions):
            return Response({'error': 'Mentions invalides.'}, status=status.HTTP_400_BAD_REQUEST)
        inbox.add_note(conversation, request.user, request.data.get('body'), mentions)
        return Response(_detail(conversation, member, request), status=status.HTTP_201_CREATED)


class InboxTeamView(APIView):
    """People a conversation can be handed to or mention."""

    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request):
        member = request.crm_member
        people = inbox.team_payload(member.supplier)
        if member.role != Role.MANAGER:
            # A representative only needs the managers and themselves.
            people = [p for p in people if p['role'] == Role.MANAGER or p['id'] == request.user.pk]
        return Response({'results': people})


class NotificationListView(APIView):
    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request):
        rows = Notification.objects.filter(
            recipient=request.user, supplier=request.crm_member.supplier
        )
        return Response(
            {
                'unread': rows.filter(read_at__isnull=True).count(),
                'results': [
                    {
                        'id': n.pk,
                        'kind': n.kind,
                        'text': n.text,
                        'conversationId': n.conversation_id,
                        'read': n.read_at is not None,
                        'createdAt': n.created_at,
                    }
                    for n in rows[:30]
                ],
            }
        )

    def post(self, request):
        """Mark as read: `{"ids": [...]}` or `{"all": true}`."""
        rows = Notification.objects.filter(
            recipient=request.user,
            supplier=request.crm_member.supplier,
            read_at__isnull=True,
        )
        if not request.data.get('all'):
            ids = request.data.get('ids') or []
            if not isinstance(ids, list):
                return Response({'error': 'Liste invalide.'}, status=status.HTTP_400_BAD_REQUEST)
            rows = rows.filter(pk__in=ids)
        rows.update(read_at=timezone.now())
        return Response({'ok': True})


class ChannelListView(APIView):
    """The state of every channel, as it really is. Nothing here is simulated."""

    permission_classes = [IsAuthenticated, IsMember]

    CHANNELS = [
        ('paknomik', 'Paknomik', 'connected', 'Messages et demandes de devis de la plateforme.'),
        ('email', 'E-mail', 'not_connected', 'Pas encore disponible : prochaine étape.'),
        ('whatsapp', 'WhatsApp', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
        ('messenger', 'Messenger', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
        ('instagram', 'Instagram', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
    ]

    def get(self, request):
        return Response(
            {
                'results': [
                    {'channel': c, 'label': label, 'status': state, 'detail': detail}
                    for c, label, state, detail in self.CHANNELS
                ]
            }
        )
