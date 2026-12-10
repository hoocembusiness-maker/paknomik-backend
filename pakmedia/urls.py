"""Routes mounted under /api/pakmedia/."""

from django.urls import path

from pakmedia import api

urlpatterns = [
    path('feed/', api.FeedView.as_view(), name='pakmedia_feed'),
    path('posts/', api.PostCreateView.as_view(), name='pakmedia_posts'),
    path('posts/<int:pk>/comments/', api.CommentCreateView.as_view(), name='pakmedia_comments'),
    path('posts/<int:pk>/private/', api.PrivateContactView.as_view(), name='pakmedia_private'),
    path('posts/<slug:slug>/', api.PostDetailView.as_view(), name='pakmedia_detail'),
    path('threads/<int:pk>/messages/', api.ThreadMessagesView.as_view(), name='pakmedia_messages'),
    path('quota/', api.QuotaView.as_view(), name='pakmedia_quota'),
    path('banners/', api.BannerListView.as_view(), name='pakmedia_banners'),
]
