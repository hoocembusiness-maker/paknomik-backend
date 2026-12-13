import hashlib
import hmac
import io
import json
import time
from unittest import mock

from django.test import Client

from communication_hub import social
from communication_hub.models import Conversation, SocialMessage
from communication_hub.tests import BASE, Base, client_for

URL = '/api/webhooks/messenger/'
ENV = {
    'HUB_WHATSAPP_APP_SECRET': 'test-secret',
    'HUB_WHATSAPP_VERIFY_TOKEN': 'test-verify',
    'HUB_MESSENGER_PAGE_TOKEN': 'test-page-token',
}


def event(mid='m.1', text='Bonjour', age=0, echo=False):
    contact, page = {'id': '5550001234'}, {'id': '999'}
    message = {'mid': mid, 'text': text}
    if echo:
        message['is_echo'] = True
    return {
        'object': 'page',
        'entry': [
            {
                'messaging': [
                    {
                        'sender': page if echo else contact,
                        'recipient': contact if echo else page,
                        'timestamp': (int(time.time()) - age) * 1000,
                        'message': message,
                    }
                ]
            }
        ],
    }


def answer(data):
    return io.BytesIO(json.dumps(data).encode())


class MessengerTests(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict('os.environ', ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload, secret='test-secret'):
        body = json.dumps(payload).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        profile = answer({'first_name': 'Sara', 'last_name': 'B'})
        with mock.patch('urllib.request.urlopen', return_value=profile), \
                self.captureOnCommitCallbacks(execute=True):
            return Client(enforce_csrf_checks=True).post(
                URL, data=body, content_type='application/json',
                HTTP_X_HUB_SIGNATURE_256=f'sha256={signature}',
            )

    def reply(self):
        conversation = Conversation.objects.get(source_type='messenger')
        return client_for(self.owner).post(
            f'{BASE}/conversations/{conversation.pk}/replies/',
            {'body': 'Avec plaisir.'},
            format='json',
        )

    def test_a_message_becomes_a_conversation_once(self):
        self.assertEqual(self.post(event()).status_code, 200)
        self.post(event())
        conversation = Conversation.objects.get(source_type='messenger')
        self.assertEqual(conversation.channel, 'messenger')
        self.assertEqual(conversation.contact_label, 'Sara B')
        self.assertEqual(conversation.entries.count(), 1)

    def test_a_forged_call_is_refused(self):
        self.assertEqual(self.post(event(), secret='forged').status_code, 403)
        self.assertFalse(SocialMessage.objects.exists())

    def test_a_reply_is_sent_and_its_echo_is_not_duplicated(self):
        self.post(event())
        with mock.patch(
            'urllib.request.urlopen', return_value=answer({'message_id': 'm.out'})
        ) as urlopen:
            self.assertEqual(self.reply().status_code, 201)
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent['recipient']['id'], '5550001234')
        self.assertEqual(sent['message']['text'], 'Avec plaisir.')
        self.post(event(mid='m.out', text='Avec plaisir.', echo=True))
        conversation = Conversation.objects.get(source_type='messenger')
        self.assertEqual(conversation.entries.count(), 2)
        self.assertEqual(SocialMessage.objects.get(message_id='m.out').sent_by, self.owner)

    def test_an_echo_under_another_id_is_not_duplicated(self):
        self.post(event())
        with mock.patch('urllib.request.urlopen', return_value=answer({'message_id': 'm.out'})):
            self.assertEqual(self.reply().status_code, 201)
        self.post(event(mid='m.other', text='Avec plaisir.', echo=True))
        self.assertEqual(SocialMessage.objects.filter(is_outbound=True).count(), 1)
        # Something else written from Meta's own inbox is still kept.
        self.post(event(mid='m.inbox', text='Depuis Meta', echo=True))
        self.assertEqual(SocialMessage.objects.filter(is_outbound=True).count(), 2)

    def test_an_echo_arriving_before_the_reply_is_saved_is_removed(self):
        self.post(event())

        def meta(*args, **kwargs):
            social.receive(social.MESSENGER, event(mid='m.early', text='Avec plaisir.', echo=True))
            return answer({'message_id': 'm.out'})

        with self.captureOnCommitCallbacks(execute=True):
            with mock.patch('urllib.request.urlopen', side_effect=meta):
                self.assertEqual(self.reply().status_code, 201)
        self.assertEqual(
            list(SocialMessage.objects.filter(is_outbound=True).values_list('message_id', flat=True)),
            ['m.out'],
        )

    def test_no_reply_after_24_hours(self):
        self.post(event(age=25 * 3600))
        with mock.patch('urllib.request.urlopen') as urlopen:
            response = self.reply()
        self.assertEqual(response.status_code, 503)
        self.assertIn('24 heures', response.data['error'])
        urlopen.assert_not_called()


class InstagramTests(Base):
    env = {
        'HUB_INSTAGRAM_APP_SECRET': 'ig-secret',
        'HUB_INSTAGRAM_TOKEN': 'IG-test-token',
        'HUB_WHATSAPP_APP_SECRET': 'test-secret',
    }

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict('os.environ', self.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, secret='ig-secret'):
        payload = event()
        payload['object'] = 'instagram'
        body = json.dumps(payload).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        profile = answer({'username': 'sara.pack'})
        with mock.patch('urllib.request.urlopen', return_value=profile), \
                self.captureOnCommitCallbacks(execute=True):
            return Client(enforce_csrf_checks=True).post(
                '/api/webhooks/instagram/', data=body, content_type='application/json',
                HTTP_X_HUB_SIGNATURE_256=f'sha256={signature}',
            )

    def test_a_message_is_received_and_answered_on_instagram(self):
        self.assertEqual(self.post().status_code, 200)
        conversation = Conversation.objects.get(source_type='instagram')
        self.assertEqual(conversation.contact_label, 'sara.pack')
        with mock.patch(
            'urllib.request.urlopen', return_value=answer({'message_id': 'ig.out'})
        ) as urlopen:
            response = client_for(self.owner).post(
                f'{BASE}/conversations/{conversation.pk}/replies/',
                {'body': 'Bonjour Sara.'},
                format='json',
            )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(urlopen.call_args.args[0].full_url.startswith(
            'https://graph.instagram.com/'
        ))
        self.assertEqual(conversation.entries.count(), 2)

    def test_a_call_signed_with_an_unknown_secret_is_refused(self):
        self.assertEqual(self.post(secret='forged').status_code, 403)
        self.assertFalse(SocialMessage.objects.exists())

    def test_facebook_login_signs_with_the_app_secret_and_uses_facebook(self):
        self.assertEqual(self.post(secret='test-secret').status_code, 200)
        conversation = Conversation.objects.get(source_type='instagram')
        with mock.patch.dict('os.environ', {'HUB_INSTAGRAM_TOKEN': 'EAA-page-token'}), \
                mock.patch(
                    'urllib.request.urlopen', return_value=answer({'message_id': 'ig.out'})
                ) as urlopen:
            response = client_for(self.owner).post(
                f'{BASE}/conversations/{conversation.pk}/replies/',
                {'body': 'Bonjour.'},
                format='json',
            )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(urlopen.call_args.args[0].full_url.startswith(
            'https://graph.facebook.com/'
        ))

