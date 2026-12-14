"""Routes mounted under /api/admin/hub/."""

from django.urls import path

from communication_hub import api

urlpatterns = [
    path('summary/', api.SummaryView.as_view(), name='hub_summary'),
    path('assignees/', api.AssigneeListView.as_view(), name='hub_assignees'),
    path('mail/fetch/', api.MailFetchView.as_view(), name='hub_mail_fetch'),
    path('conversations/', api.ConversationListView.as_view(), name='hub_conversations'),
    path(
        'conversations/<int:pk>/',
        api.ConversationDetailView.as_view(),
        name='hub_conversation',
    ),
    path(
        'conversations/<int:pk>/entries/',
        api.ConversationEntriesView.as_view(),
        name='hub_entries',
    ),
    path(
        'conversations/<int:pk>/entries/<int:entry_id>/file/',
        api.EntryFileView.as_view(),
        name='hub_entry_file',
    ),
    path(
        'conversations/<int:pk>/read/',
        api.ConversationReadView.as_view(),
        name='hub_read',
    ),
    path(
        'conversations/<int:pk>/notes/',
        api.ConversationNoteView.as_view(),
        name='hub_notes',
    ),
    path(
        'conversations/<int:pk>/replies/',
        api.ConversationReplyView.as_view(),
        name='hub_replies',
    ),
]
