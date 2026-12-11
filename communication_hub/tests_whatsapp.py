import hashlib
import hmac
import io
import json
import time
import urllib.error
from unittest import mock

from django.test import Client

from communication_hub.models import Conversation, WhatsAppMessage
from communication_hub.tests import BASE, Base, client_for

URL = '/api/webhooks/whatsapp/'
ENV = {
    'HUB_WHATSAPP_TOKEN': 'test-token',
    'HUB_WHATSAPP_PHONE_NUMBER_ID': '111',
    'HUB_WHATSAPP_APP_SECRET': 'test-secret',
    'HUB_WHATSAPP_VERIFY_TOKEN': 'test-verify',
}


def event(message_id='wamid.1', text='Bonjour', age=0, number_id='111', statuses=None):
    value = {'metadata': {'phone_number_id': number_id}}
    if statuses:
        value['statuses'] = statuses
    else:
        value['contacts'] = [{'wa_id': '213555000000', 'profile': {'name': 'Ali'}}]
        value['messages'] = [
            {
                'id': message_id,
                'from': '213555000000',
                'timestamp': str(int(time.time()) - age),
                'type': 'text',
                'text': {'body': text},
            }
        ]
    return {'entry': [{'changes': [{'field': 'messages', 'value': value}]}]}


class WhatsAppTests(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict('os.environ', ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload, secret='test-secret'):
        body = json.dumps(payload).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        with self.captureOnCommitCallbacks(execute=True):
            return Client(enforce_csrf_checks=True).post(
                URL, data=body, content_type='application/json',
                HTTP_X_HUB_SIGNATURE_256=f'sha256={signature}',
            )

    def reply(self):
        conversation = Conversation.objects.get(source_type='whatsapp')
        return client_for(self.owner).post(
            f'{BASE}/conversations/{conversation.pk}/replies/',
            {'body': 'Oui, disponible.'},
            format='json',
        )

    def test_meta_can_register_the_webhook_only_with_the_verify_token(self):
        query = {'hub.mode': 'subscribe', 'hub.challenge': '42', 'hub.verify_token': 'test-verify'}
        self.assertEqual(Client().get(URL, query).content, b'42')
        query['hub.verify_token'] = 'wrong'
        self.assertEqual(Client().get(URL, query).status_code, 403)

    def test_a_message_becomes_a_conversation_once(self):
        self.assertEqual(self.post(event()).status_code, 200)
        self.post(event())
        conversation = Conversation.objects.get(source_type='whatsapp')
        self.assertEqual(conversation.contact_label, 'Ali (+213555000000)')
        self.assertEqual(conversation.entries.count(), 1)

    def test_a_forged_call_is_refused(self):
        self.assertEqual(self.post(event(), secret='forged').status_code, 403)
        with mock.patch.dict('os.environ', {'HUB_WHATSAPP_APP_SECRET': ''}):
            self.assertEqual(self.post(event(), secret='').status_code, 403)
        self.assertFalse(WhatsAppMessage.objects.exists())

    def test_messages_for_another_number_are_ignored(self):
        self.post(event(number_id='999'))
        self.assertFalse(WhatsAppMessage.objects.exists())

    def test_a_reply_is_sent_and_a_failed_delivery_is_shown(self):
        self.post(event())
        answer = io.BytesIO(json.dumps({'messages': [{'id': 'wamid.out'}]}).encode())
        with mock.patch('urllib.request.urlopen', return_value=answer) as urlopen:
            self.assertEqual(self.reply().status_code, 201)
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent['to'], '213555000000')
        self.assertEqual(sent['text']['body'], 'Oui, disponible.')
        self.post(event(statuses=[{'id': 'wamid.out', 'status': 'failed'}]))
        self.assertTrue(WhatsAppMessage.objects.get(message_id='wamid.out').failed)

    def test_no_reply_after_24_hours(self):
        self.post(event(age=25 * 3600))
        with mock.patch('urllib.request.urlopen') as urlopen:
            response = self.reply()
        self.assertEqual(response.status_code, 503)
        self.assertIn('24 heures', response.data['error'])
        urlopen.assert_not_called()

    def test_a_refusal_from_meta_records_nothing(self):
        self.post(event())
        refusal = urllib.error.HTTPError(
            'u', 401, 'no', {}, io.BytesIO(json.dumps({'error': {'code': 190}}).encode())
        )
        with mock.patch('urllib.request.urlopen', side_effect=refusal), \
                self.assertLogs('communication_hub.whatsapp', 'WARNING'):
            response = self.reply()
        self.assertEqual(response.status_code, 503)
        self.assertFalse(WhatsAppMessage.objects.filter(is_outbound=True).exists())
