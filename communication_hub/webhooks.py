"""Public endpoints called by external platforms. Each call is authenticated by signature."""

import hmac
import json
import os

from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from communication_hub import social, whatsapp

MAX_PAYLOAD = 1024 * 1024


@method_decorator(csrf_exempt, name='dispatch')
class MetaWebhook(View):
    """The channels share one Meta app and its verify token."""

    receive = None

    def get(self, request):
        """Meta calls this once, when the webhook address is registered."""
        expected = whatsapp.config()['verify_token']
        received = request.GET.get('hub.verify_token', '')
        if (
            expected
            and request.GET.get('hub.mode') == 'subscribe'
            and hmac.compare_digest(expected.encode(), received.encode())
        ):
            return HttpResponse(request.GET.get('hub.challenge', ''), content_type='text/plain')
        return HttpResponse(status=403)

    def signed(self, body, header) -> bool:
        return whatsapp.valid_signature(body, header)

    def post(self, request):
        body = request.body
        if len(body) > MAX_PAYLOAD:
            return HttpResponse(status=413)
        if not self.signed(body, request.headers.get('X-Hub-Signature-256', '')):
            return HttpResponse(status=403)
        try:
            payload = json.loads(body)
        except ValueError:
            return HttpResponse(status=400)
        if isinstance(payload, dict):
            # An error here returns 500, and Meta sends the event again later.
            self.receive(payload)
        return HttpResponse(status=200)


class WhatsAppWebhook(MetaWebhook):
    receive = staticmethod(whatsapp.receive)


class MessengerWebhook(MetaWebhook):
    receive = staticmethod(lambda payload: social.receive(social.MESSENGER, payload))


class InstagramWebhook(MetaWebhook):
    receive = staticmethod(lambda payload: social.receive(social.INSTAGRAM, payload))

    def signed(self, body, header) -> bool:
        # "Instagram login" signs with its own secret, "Facebook login" with the app's.
        secret = os.getenv('HUB_INSTAGRAM_APP_SECRET', '').strip()
        return whatsapp.valid_signature(body, header, secret) or super().signed(body, header)
