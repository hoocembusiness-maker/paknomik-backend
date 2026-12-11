"""Staff API, mounted under /api/admin/hub/."""

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.pagination import CursorPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from communication_hub import actions, mailbox, serializers, services
from communication_hub.models import Conversation, HubEntry
from communication_hub.permissions import (
    HUB_PERMISSIONS,
    can_manage,
    can_read_private,
    can_reply,
)
from user import rbac


class InboxPagination(CursorPagination):
    page_size = 30
    ordering = ('-last_message_at', '-id')


class TimelinePagination(CursorPagination):
    """Newest first: the first page is the end of the conversation."""

    page_size = 50
    ordering = ('-occurred_at', '-id')


def _choice(request, name, allowed):
    value = (request.query_params.get(name) or '').strip()
    if value and value not in allowed:
        raise ValidationError({'error': f'Filtre {name} invalide.'})
    return value


class HubView(APIView):
    permission_classes = HUB_PERMISSIONS

    def get_conversation(self, pk):
        return get_object_or_404(services.conversations_for(self.request.user), pk=pk)


class SummaryView(HubView):
    def get(self, request):
        return Response(services.summary(request.user))


class MailFetchView(HubView):
    """Imports the new mails now. There is no background worker to do it alone."""

    def post(self, request):
        if not can_manage(request.user):
            return Response(
                {'error': "Vous n'avez pas la permission requise pour cette action."},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            return Response(mailbox.fetch())
        except mailbox.MailboxError as error:
            return Response({'error': str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


class ConversationListView(HubView):
    def get(self, request):
        queryset = services.conversations_for(request.user)
        source = _choice(request, 'source', Conversation.Source.values)
        state = _choice(request, 'status', Conversation.Status.values)
        channel = _choice(request, 'channel', Conversation.Channel.values)
        assigned = _choice(request, 'assigned', ('me', 'none'))
        if source:
            queryset = queryset.filter(source_type=source)
        if state:
            queryset = queryset.filter(status=state)
        if channel:
            queryset = queryset.filter(channel=channel)
        if assigned == 'me':
            queryset = queryset.filter(assigned_to=request.user)
        elif assigned == 'none':
            queryset = queryset.filter(assigned_to__isnull=True)
        if request.query_params.get('unread') == '1':
            queryset = services.unread(queryset)
        term = (request.query_params.get('q') or '').strip()[:100]
        if term:
            queryset = services.search(queryset, term)
        paginator = InboxPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            [serializers.conversation_payload(item) for item in page]
        )


class ConversationDetailView(HubView):
    def get(self, request, pk):
        return Response(self._detail(self.get_conversation(pk)))

    def patch(self, request, pk):
        rbac.require_permission(request.user, rbac.COMMUNICATIONS_MANAGE)
        actions.update_conversation(
            self.get_conversation(pk), request.user, request.data, request=request
        )
        return Response(self._detail(self.get_conversation(pk)))

    def _detail(self, conversation):
        user = self.request.user
        manage = can_manage(user)
        data = serializers.conversation_payload(conversation)
        data['links'] = [
            serializers.link_payload(link)
            for link in conversation.links.select_related('target_content_type')
        ]
        data['canReadContent'] = not conversation.is_private or can_read_private(user)
        data['canManage'] = manage
        data['canReply'] = can_reply(conversation, user)
        data['allowedStatuses'] = conversation.allowed_statuses if manage else []
        return data


class AssigneeListView(HubView):
    def get(self, request):
        return Response([serializers.person_payload(user) for user in actions.assignees()])


class ConversationNoteView(HubView):
    def post(self, request, pk):
        rbac.require_permission(request.user, rbac.COMMUNICATIONS_MANAGE)
        actions.add_note(self.get_conversation(pk), request.user, request.data.get('body'))
        return Response({'ok': True}, status=status.HTTP_201_CREATED)


class ConversationReplyView(HubView):
    def post(self, request, pk):
        rbac.require_permission(request.user, rbac.COMMUNICATIONS_REPLY)
        conversation = self.get_conversation(pk)
        actions.reply(conversation, request.user, request.data.get('body'))
        services.mark_read(conversation, request.user)
        return Response({'ok': True}, status=status.HTTP_201_CREATED)


class ConversationEntriesView(HubView):
    def get(self, request, pk):
        conversation = self.get_conversation(pk)
        restricted = conversation.is_private and not can_read_private(request.user)
        paginator = TimelinePagination()
        page = paginator.paginate_queryset(
            services.timeline(conversation), request, view=self
        )
        # Private text is not even loaded without the permission; notes always are.
        texts = services.entry_texts(
            [e for e in page if not restricted or e.kind == HubEntry.Kind.NOTE]
        )
        private_text_served = any(entry.kind != HubEntry.Kind.NOTE for entry in page)
        if conversation.is_private and not restricted and private_text_served:
            rbac.log_audit(
                request.user,
                'communications.private_read',
                entity_type='HubConversation',
                entity_id=conversation.pk,
                request=request,
            )
        return paginator.get_paginated_response(
            [serializers.entry_payload(entry, texts, restricted=restricted) for entry in page]
        )


class ConversationReadView(HubView):
    def post(self, request, pk):
        services.mark_read(self.get_conversation(pk), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
