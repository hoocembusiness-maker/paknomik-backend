"""
URL configuration for paknomik project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.conf.urls.static import static  # type: ignore
from django.conf import settings  # type: ignore
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.views.static import serve

from communication_hub.webhooks import InstagramWebhook, MessengerWebhook, WhatsAppWebhook
from pakmedia import views as pakmedia_views
from user.oauth_views import GoogleOAuthLoginView
urlpatterns = [
    path('admin/', admin.site.urls)
    ,path('',include('home.urls')),
    path('',include('user.urls')),
    path('api/pakmedia/', include('pakmedia.urls')),
    path('api/admin/hub/', include('communication_hub.urls')),
    path('api/crm/v2/', include('crm.urls')),
    path('api/webhooks/whatsapp/', WhatsAppWebhook.as_view(), name='hub_whatsapp_webhook'),
    path('api/webhooks/messenger/', MessengerWebhook.as_view(), name='hub_messenger_webhook'),
    path('api/webhooks/instagram/', InstagramWebhook.as_view(), name='hub_instagram_webhook'),
    path('api/', include('user.api.urls')),
    path('pakmedia/<slug:slug>/', pakmedia_views.post_page, name='pakmedia_page'),
    path('sitemap.xml', pakmedia_views.sitemap, name='sitemap'),
    path('auth/', include('django.contrib.auth.urls')),
]
if settings.DEBUG:
    urlpatterns.append(path("__reload__/", include("django_browser_reload.urls")))
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
if settings.SERVE_MEDIA and not settings.DEBUG:
    urlpatterns.append(
        re_path(
            r'^media/(?P<path>.*)$',
            serve,
            {'document_root': settings.MEDIA_ROOT},
        )
    )
urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
urlpatterns += staticfiles_urlpatterns()
urlpatterns.append(
    path('accounts/google/login/', GoogleOAuthLoginView.as_view(), name='google_login')
)
urlpatterns.append(path('accounts/', include('allauth.urls')))