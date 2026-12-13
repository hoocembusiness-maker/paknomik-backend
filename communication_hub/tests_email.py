import json
from email.message import EmailMessage as Mail
from email.utils import format_datetime
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from communication_hub import mailbox
from communication_hub.models import Conversation, EmailMessage
from communication_hub.tests import BASE, Base, client_for, make_user


def mail(message_id, sender='Client <client@example.com>', subject='Un devis',
         text='Bonjour', html=None, reply_to=None, attachment=None):
    message = Mail()
    message['Message-ID'] = message_id
    message['From'] = sender
    message['To'] = 'contact@paknomik.com'
    message['Subject'] = subject
    message['Date'] = format_datetime(timezone.now())
    if reply_to:
        message['In-Reply-To'] = reply_to
    if html:
        message.set_content(html, subtype='html')
    else:
        message.set_content(text)
    if attachment:
        message.add_attachment(b'data', maintype='application', subtype='pdf',
                               filename=attachment)
    return message.as_bytes()


class FakeImap:
    def __init__(self, mails):
        self.mails = mails
        self.readonly = None
        self.fetched = []

    def login(self, user, password):
        return 'OK', []

    def logout(self):
        return 'BYE', []

    def select(self, name, readonly=False):
        self.readonly = readonly
        return 'OK', [b'1']

    def uid(self, command, *args):
        if command == 'search':
            return 'OK', [b' '.join(str(i + 1).encode() for i in range(len(self.mails)))]
        raw = self.mails[int(args[0]) - 1]
        self.fetched.append(args[1])
        return 'OK', [(f'1 (RFC822.SIZE {len(raw)} BODY[] {{{len(raw)}}}'.encode(), raw), b')']


@override_settings(RESEND_API_KEY='')
class EmailTests(Base):
    def fetch(self, *mails):
        server = FakeImap(list(mails))
        with mock.patch.dict('os.environ', {'HUB_IMAP_PASSWORD': 'test-only'}), \
                mock.patch('imaplib.IMAP4_SSL', return_value=server), \
                self.captureOnCommitCallbacks(execute=True):
            result = mailbox.fetch()
        return server, result

    def test_a_mail_becomes_a_conversation(self):
        server, result = self.fetch(mail('<a@x>', attachment='plan.pdf'))
        self.assertEqual(result['new'], 1)
        conversation = Conversation.objects.get(source_type=Conversation.Source.EMAIL)
        self.assertEqual(conversation.channel, Conversation.Channel.EMAIL)
        self.assertEqual(conversation.contact_label, 'Client <client@example.com>')
        self.assertIsNone(conversation.contact_user)
        self.assertEqual(conversation.subject, 'Un devis')
        entries = client_for(self.owner).get(f'{BASE}/conversations/{conversation.pk}/entries/')
        self.assertIn('Bonjour', entries.data['results'][0]['body'])
        self.assertIn('plan.pdf', entries.data['results'][0]['body'])

    def test_the_mailbox_is_never_modified(self):
        server, _ = self.fetch(mail('<a@x>'))
        self.assertIs(server.readonly, True)
        self.assertTrue(all('PEEK' in query for query in server.fetched))

    def test_fetching_twice_does_not_duplicate(self):
        self.fetch(mail('<a@x>'))
        _, result = self.fetch(mail('<a@x>'))
        self.assertEqual(result['new'], 0)
        self.assertEqual(EmailMessage.objects.count(), 1)

    def test_a_reply_joins_the_thread_and_reopens_it(self):
        self.fetch(mail('<a@x>'))
        Conversation.objects.filter(source_type='email').update(status='closed')
        self.fetch(mail('<a@x>'), mail('<b@x>', subject='Re: Un devis', reply_to='<a@x>'))
        conversation = Conversation.objects.get(source_type='email')
        self.assertEqual(conversation.entries.count(), 2)
        self.assertEqual(conversation.subject, 'Un devis')
        self.assertEqual(conversation.status, 'open')

    def test_html_is_reduced_to_text(self):
        self.fetch(mail('<a@x>', html='<style>p{}</style><p>Salut</p><script>alert(1)</script>'))
        self.assertEqual(EmailMessage.objects.get().body, 'Salut')

    def test_endpoint_explains_a_missing_password(self):
        with mock.patch.dict('os.environ', {'HUB_IMAP_PASSWORD': ''}):
            response = client_for(self.owner).post(f'{BASE}/mail/fetch/')
        self.assertEqual(response.status_code, 503)
        self.assertIn('HUB_IMAP_PASSWORD', response.data['error'])

    def test_endpoint_is_staff_only(self):
        response = client_for(make_user('curieux')).post(f'{BASE}/mail/fetch/')
        self.assertEqual(response.status_code, 403)

    def reply(self, conversation, user=None):
        return client_for(user or self.owner).post(
            f'{BASE}/conversations/{conversation.pk}/replies/',
            {'body': 'Voici notre offre.'},
            format='json',
        )

    def test_a_reply_is_mailed_to_the_sender_and_kept(self):
        self.fetch(mail('<a@x>'))
        conversation = Conversation.objects.get(source_type='email')
        with mock.patch.dict('os.environ', {'HUB_IMAP_PASSWORD': 'test-only'}), \
                mock.patch('smtplib.SMTP_SSL') as smtp:
            response = self.reply(conversation)
        self.assertEqual(response.status_code, 201)
        sent = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(sent['To'], 'client@example.com')
        self.assertEqual(sent['Subject'], 'Re: Un devis')
        self.assertEqual(sent['In-Reply-To'], '<a@x>')
        stored = EmailMessage.objects.get(is_outbound=True)
        self.assertEqual(stored.sent_by, self.owner)
        self.assertEqual(conversation.entries.count(), 2)

    def test_a_failed_send_records_nothing(self):
        self.fetch(mail('<a@x>'))
        conversation = Conversation.objects.get(source_type='email')
        with mock.patch.dict('os.environ', {'HUB_IMAP_PASSWORD': 'test-only'}), \
                mock.patch('smtplib.SMTP_SSL', side_effect=OSError('down')), \
                self.assertLogs('communication_hub.mailbox', 'ERROR'):
            response = self.reply(conversation)
        self.assertEqual(response.status_code, 503)
        self.assertIn('error', response.data)
        self.assertFalse(EmailMessage.objects.filter(is_outbound=True).exists())

    @override_settings(RESEND_API_KEY='test-key')
    def test_a_reply_goes_through_resend_when_it_is_configured(self):
        self.fetch(mail('<a@x>'))
        conversation = Conversation.objects.get(source_type='email')
        with mock.patch.dict('os.environ', {'HUB_IMAP_PASSWORD': 'test-only'}), \
                mock.patch('smtplib.SMTP_SSL') as smtp, \
                mock.patch('urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.status = 200
            response = self.reply(conversation)
        self.assertEqual(response.status_code, 201)
        smtp.assert_not_called()
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent['from'], 'Paknomik <contact@paknomik.com>')
        self.assertEqual(sent['to'], ['client@example.com'])
        self.assertEqual(sent['reply_to'], ['contact@paknomik.com'])
        self.assertEqual(sent['headers']['In-Reply-To'], '<a@x>')
