"""Inbox routes, mounted under /api/crm/v2/inbox/."""

from django.db.models import Count, Q
from django.http import FileResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from crm import email_channel, email_providers, inbox
from crm.access import IsManager, IsMember
from crm.models import ChannelAccount, ChannelAttachment, Conversation, Notification, Role
from user import rbac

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
                | Q(subject__icontains=search)
                | Q(contact_name__icontains=search)
                | Q(channel_messages__body__icontains=search)
            )

        rows = list(queryset.distinct()[:PAGE])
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
        if conversation.kind == Conversation.Kind.DIRECT:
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


class NotifyPrefsView(APIView):
    """Each person's own choice: be warned of inbox alerts by e-mail."""

    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request):
        return Response({'email': request.crm_member.notify_email})

    def patch(self, request):
        value = request.data.get('email')
        if not isinstance(value, bool):
            return Response({'error': 'Valeur invalide.'}, status=status.HTTP_400_BAD_REQUEST)
        member = request.crm_member
        member.notify_email = value
        member.save(update_fields=['notify_email', 'updated_at'])
        return Response({'email': member.notify_email})


class ChannelListView(APIView):
    """The state of every channel, as it really is. Nothing here is simulated."""

    permission_classes = [IsAuthenticated, IsMember]

    CHANNELS = [
        ('paknomik', 'Paknomik', 'connected', 'Messages et demandes de devis de la plateforme.'),
        ('whatsapp', 'WhatsApp', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
        ('messenger', 'Messenger', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
        ('instagram', 'Instagram', 'not_connected', 'Pas encore disponible : demande une validation de Meta.'),
    ]

    def get(self, request):
        rows = [
            {'channel': c, 'label': label, 'status': state, 'detail': detail}
            for c, label, state, detail in self.CHANNELS
        ]
        accounts = ChannelAccount.objects.filter(supplier=request.crm_member.supplier).exclude(
            status=ChannelAccount.Status.DISABLED
        )
        if request.crm_member.role != Role.MANAGER:
            accounts = accounts.none()
        email = [
            {
                'channel': 'email',
                'label': f'E-mail : {a.address}',
                'status': a.status,
                'detail': a.last_error or 'Vos messages sont lus et vos réponses envoyées depuis cette adresse.',
                'accountId': a.pk,
                'lastSyncAt': a.last_sync_at,
            }
            for a in accounts
        ]
        if not email:
            email = [
                {
                    'channel': 'email',
                    'label': 'E-mail',
                    'status': 'not_connected',
                    'detail': 'Aucune boîte e-mail connectée.',
                }
            ]
        rows[1:1] = email
        return Response({'results': rows})


def _account_payload(account) -> dict:
    # No password, encrypted or not, ever leaves the server.
    return {
        'id': account.pk,
        'address': account.address,
        'label': account.label,
        'username': account.username,
        'imapHost': account.imap_host,
        'imapPort': account.imap_port,
        'smtpHost': account.smtp_host,
        'smtpPort': account.smtp_port,
        'smtpSecurity': account.smtp_security,
        'signature': account.signature,
        'ownerUserId': account.owner_id,
        'status': account.status,
        'lastSyncAt': account.last_sync_at,
        'lastError': account.last_error,
    }


class AccountListView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def get(self, request):
        rows = ChannelAccount.objects.filter(supplier=request.crm_member.supplier).exclude(
            status=ChannelAccount.Status.DISABLED
        )
        return Response({'results': [_account_payload(a) for a in rows]})

    def post(self, request):
        member = request.crm_member
        owner = None
        owner_id = request.data.get('ownerUserId')
        if owner_id not in (None, ''):
            users, _ = inbox.team_users(member.supplier)
            owner = users.filter(pk=owner_id).first() if str(owner_id).isdigit() else None
            if owner is None:
                return Response(
                    {'error': 'Ce membre ne fait pas partie de votre équipe.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        account = email_channel.connect_account(member.supplier, request.data, owner=owner)
        rbac.log_audit(
            request.user,
            'inbox.channel_connect',
            entity_type='crm.ChannelAccount',
            entity_id=account.pk,
            new_value={'address': account.address, 'channel': 'email'},
            request=request,
        )
        return Response(_account_payload(account), status=status.HTTP_201_CREATED)


def _own_account(request, pk) -> ChannelAccount:
    account = ChannelAccount.objects.filter(supplier=request.crm_member.supplier, pk=pk).first()
    if account is None:
        raise NotFound()
    return account


class AccountDetectView(APIView):
    """Which help to show for an address: known providers, then one quick, cached DNS lookup."""

    permission_classes = [IsAuthenticated, IsManager]

    def get(self, request):
        return Response(
            email_providers.help_for(request.query_params.get('address', ''), lookup_mx=True)
        )


class AccountDetailView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def patch(self, request, pk):
        account = _own_account(request, pk)
        if 'signature' in request.data:
            account.signature = (request.data.get('signature') or '')[:1000]
        if 'label' in request.data:
            account.label = email_channel.clean_header(request.data.get('label'), 80)
        account.save(update_fields=['signature', 'label', 'updated_at'])
        return Response(_account_payload(account))

    def delete(self, request, pk):
        account = _own_account(request, pk)
        email_channel.disconnect_account(account)
        rbac.log_audit(
            request.user,
            'inbox.channel_disconnect',
            entity_type='crm.ChannelAccount',
            entity_id=account.pk,
            old_value={'address': account.address, 'channel': 'email'},
            request=request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class AccountSyncView(APIView):
    permission_classes = [IsAuthenticated, IsManager]

    def post(self, request, pk):
        account = _own_account(request, pk)
        stored = email_channel.sync_account(account)
        account.refresh_from_db()
        return Response({'stored': stored, 'account': _account_payload(account)})


class AttachmentDownloadView(APIView):
    """Private download: only someone who can open the conversation gets the file."""

    permission_classes = [IsAuthenticated, IsMember]

    def get(self, request, pk):
        attachment = ChannelAttachment.objects.filter(
            pk=pk, message__conversation__supplier=request.crm_member.supplier
        ).select_related('message__conversation').first()
        if attachment is None:
            raise NotFound()
        inbox.get_conversation(request.crm_member, attachment.message.conversation_id)
        try:
            handle = attachment.file.open('rb')
        except FileNotFoundError:
            raise NotFound()
        kind = attachment.content_type if attachment.content_type in email_channel.INLINE_IMAGES else 'application/octet-stream'
        response = FileResponse(handle, content_type=kind, as_attachment=kind == 'application/octet-stream', filename=attachment.filename)
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = "default-src 'none'; sandbox"
        response['Cache-Control'] = 'private, no-store'
        return response
