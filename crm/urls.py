"""Routes mounted under /api/crm/v2/."""

from django.urls import path

from crm import api, inbox_api

urlpatterns = [
    path('me/', api.MeView.as_view(), name='crm_me'),
    path('team/', api.TeamView.as_view(), name='crm_team'),
    path('team/invitations/', api.InvitationListView.as_view(), name='crm_invitations'),
    path(
        'team/invitations/<int:pk>/',
        api.InvitationDetailView.as_view(),
        name='crm_invitation',
    ),
    path('team/members/<int:pk>/', api.MemberDetailView.as_view(), name='crm_member'),
    path('inbox/', inbox_api.InboxListView.as_view(), name='crm_inbox'),
    path('inbox/team/', inbox_api.InboxTeamView.as_view(), name='crm_inbox_team'),
    path('inbox/channels/', inbox_api.ChannelListView.as_view(), name='crm_inbox_channels'),
    path('inbox/<int:pk>/', inbox_api.InboxDetailView.as_view(), name='crm_inbox_detail'),
    path('inbox/<int:pk>/reply/', inbox_api.InboxReplyView.as_view(), name='crm_inbox_reply'),
    path('inbox/<int:pk>/assign/', inbox_api.InboxAssignView.as_view(), name='crm_inbox_assign'),
    path('inbox/<int:pk>/notes/', inbox_api.InboxNoteView.as_view(), name='crm_inbox_notes'),
    path('inbox/accounts/', inbox_api.AccountListView.as_view(), name='crm_inbox_accounts'),
    path('inbox/accounts/detect/', inbox_api.AccountDetectView.as_view(), name='crm_inbox_account_detect'),
    path('inbox/accounts/<int:pk>/', inbox_api.AccountDetailView.as_view(), name='crm_inbox_account'),
    path(
        'inbox/accounts/<int:pk>/sync/',
        inbox_api.AccountSyncView.as_view(),
        name='crm_inbox_account_sync',
    ),
    path(
        'inbox/attachments/<int:pk>/',
        inbox_api.AttachmentDownloadView.as_view(),
        name='crm_inbox_attachment',
    ),
    path('inbox/notify-prefs/', inbox_api.NotifyPrefsView.as_view(), name='crm_notify_prefs'),
    path('notifications/', inbox_api.NotificationListView.as_view(), name='crm_notifications'),
    path('invitations/lookup/', api.InvitationLookupView.as_view(), name='crm_invitation_lookup'),
    path('invitations/accept/', api.InvitationAcceptView.as_view(), name='crm_invitation_accept'),
]
