"""Routes mounted under /api/crm/v2/."""

from django.urls import path

from crm import api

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
    path('invitations/lookup/', api.InvitationLookupView.as_view(), name='crm_invitation_lookup'),
    path('invitations/accept/', api.InvitationAcceptView.as_view(), name='crm_invitation_accept'),
]
