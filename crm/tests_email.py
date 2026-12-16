import imaplib
import shutil
import tempfile
from email.message import EmailMessage
from unittest import mock

from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.urls import reverse

from crm import email_channel, email_providers
from crm.models import (
    ChannelAccount,
    ChannelAttachment,
    ChannelMessage,
    Conversation,
    InternalNote,
    Notification,
    SupplierMember,
)
from crm.tests import account, client_for
from user.models import AuditLog, Supplier

PRIVATE = tempfile.mkdtemp(prefix='crm_private_')
KEY = Fernet.generate_key().decode()

CONNECT = {
    'address': 'ventes@boites.test',
    'password': 'app-password-123',
    'imapHost': 'imap.boites.test',
    'smtpHost': 'smtp.boites.test',
    'signature': 'Cordialement, Boîtes Co',
}


def mail(sender='client@exemple.test', subject='Devis cartons', body='Bonjour', msg_id='<a1@x>',
         reply_to=None, references=None, name='Karim', attach=None, html=None, to='ventes@boites.test'):
    m = EmailMessage()
    m['From'] = f'{name} <{sender}>'
    m['To'] = to
    m['Subject'] = subject
    m['Message-ID'] = msg_id
    m['Date'] = 'Mon, 14 Dec 2026 10:00:00 +0000'
    if reply_to:
        m['In-Reply-To'] = reply_to
    if references:
        m['References'] = references
    if html:
        m.set_content('x')
        m.clear_content()
        m.set_content(html, subtype='html')
    else:
        m.set_content(body)
    for filename, ctype, data in attach or []:
        main, sub = ctype.split('/')
        m.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    return m.as_bytes()


@override_settings(TOKEN_ENCRYPTION_KEY=KEY, CRM_PRIVATE_ROOT=PRIVATE, CRM_EMAIL_ALLOW_PRIVATE_HOSTS=True)
class EmailBase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(PRIVATE, ignore_errors=True)

    def setUp(self):
        self.supplier = Supplier.objects.create(company_name='Boîtes Co', email='b@s.test')
        self.other = Supplier.objects.create(company_name='Sacs Co', email='s@s.test')
        self.boss = account('chef', supplier=self.supplier, first_name='Chef')
        self.rival = account('rival', supplier=self.other)
        self.rep = account('vendeur', first_name='Vendeur')
        self.rep2 = account('vendeur2', first_name='Autre')
        for rep in (self.rep, self.rep2):
            SupplierMember.objects.create(supplier=self.supplier, user=rep, role='commercial')

    def connect(self, **extra):
        with mock.patch.object(email_channel, '_imap_connect'), mock.patch.object(
            email_channel, '_smtp_check'
        ):
            return client_for(self.boss).post(
                reverse('crm_inbox_accounts'), {**CONNECT, **extra}, format='json'
            )

    def mailbox(self, **extra):
        self.assertEqual(self.connect(**extra).status_code, 201)
        return ChannelAccount.objects.get(supplier=self.supplier)

    def receive(self, acct, **kw):
        return email_channel.ingest(acct, mail(**kw))


class ConnectTests(EmailBase):
    def test_the_password_is_encrypted_and_never_returned(self):
        response = self.connect()
        self.assertEqual(response.status_code, 201)
        self.assertNotIn('password', str(response.data).lower())
        acct = ChannelAccount.objects.get()
        self.assertNotIn('app-password-123', acct.password_enc)
        self.assertEqual(email_channel.password_of(acct), 'app-password-123')
        listing = client_for(self.boss).get(reverse('crm_inbox_accounts'))
        self.assertNotIn('app-password-123', str(listing.data))
        self.assertNotIn(acct.password_enc, str(listing.data))
        self.assertTrue(AuditLog.objects.filter(action='inbox.channel_connect').exists())

    def test_only_a_manager_connects_or_lists_mailboxes(self):
        for call in (
            lambda c: c.post(reverse('crm_inbox_accounts'), CONNECT, format='json'),
            lambda c: c.get(reverse('crm_inbox_accounts')),
        ):
            self.assertEqual(call(client_for(self.rep)).status_code, 403)

    def test_a_refused_login_saves_nothing_and_leaks_nothing(self):
        with mock.patch.object(
            email_channel, '_imap_connect', side_effect=imaplib.IMAP4.error('AUTHENTICATIONFAILED app-password-123')
        ):
            response = client_for(self.boss).post(reverse('crm_inbox_accounts'), CONNECT, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('app-password-123', str(response.data))
        self.assertIn('Adresse ou mot de passe refusé', response.data['error'])
        self.assertEqual(response.data['code'], 'bad_credentials')
        self.assertFalse(ChannelAccount.objects.exists())

    def test_without_the_server_key_nothing_is_stored(self):
        with override_settings(TOKEN_ENCRYPTION_KEY=''), mock.patch.dict('os.environ', {'TOKEN_ENCRYPTION_KEY': ''}):
            response = self.connect()
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ChannelAccount.objects.exists())

    @override_settings(CRM_EMAIL_ALLOW_PRIVATE_HOSTS=False)
    def test_servers_inside_our_network_are_refused(self):
        for host in ('localhost', '127.0.0.1', '10.0.0.5', '169.254.169.254', 'a b'):
            response = self.connect(imapHost=host)
            self.assertEqual(response.status_code, 400, host)
        self.assertFalse(ChannelAccount.objects.exists())

    def test_disconnecting_forgets_the_password_and_keeps_the_conversations(self):
        acct = self.mailbox()
        self.receive(acct)
        response = client_for(self.boss).delete(reverse('crm_inbox_account', args=[acct.pk]))
        self.assertEqual(response.status_code, 204)
        acct.refresh_from_db()
        self.assertEqual(acct.status, 'disabled')
        self.assertEqual(acct.password_enc, '')
        self.assertEqual(Conversation.objects.filter(channel='email').count(), 1)
        self.assertTrue(AuditLog.objects.filter(action='inbox.channel_disconnect').exists())

    def test_another_supplier_cannot_touch_a_mailbox(self):
        acct = self.mailbox()
        client = client_for(self.rival)
        self.assertEqual(client.delete(reverse('crm_inbox_account', args=[acct.pk])).status_code, 404)
        self.assertEqual(client.post(reverse('crm_inbox_account_sync', args=[acct.pk])).status_code, 404)

    def test_the_connections_screen_tells_the_truth(self):
        before = client_for(self.boss).get(reverse('crm_inbox_channels')).data['results']
        self.assertEqual([r['status'] for r in before if r['channel'] == 'email'], ['not_connected'])
        acct = self.mailbox()
        rows = [r for r in client_for(self.boss).get(reverse('crm_inbox_channels')).data['results'] if r['channel'] == 'email']
        self.assertEqual(rows[0]['status'], 'connected')
        acct.status = 'error'
        acct.last_error = 'Le serveur ne répond pas.'
        acct.save()
        rows = [r for r in client_for(self.boss).get(reverse('crm_inbox_channels')).data['results'] if r['channel'] == 'email']
        self.assertEqual(rows[0]['status'], 'error')
        rep_rows = [r for r in client_for(self.rep).get(reverse('crm_inbox_channels')).data['results'] if r['channel'] == 'email']
        self.assertEqual(rep_rows[0]['status'], 'not_connected')


AUTOCONFIG = """<clientConfig><emailProvider id="x">
<incomingServer type="imap"><hostname>imap.%EMAILDOMAIN%</hostname><port>993</port><socketType>SSL</socketType></incomingServer>
<outgoingServer type="smtp"><hostname>smtp.%EMAILDOMAIN%</hostname><port>587</port><socketType>STARTTLS</socketType></outgoingServer>
</emailProvider></clientConfig>"""


class SimpleConnectTests(EmailBase):
    """Only the address and the password: the servers are found."""

    def attempt(self, address, imap=None, smtp=None, **extra):
        imap = imap or mock.MagicMock()
        with mock.patch.object(email_channel, '_imap_connect', imap) as i, mock.patch.object(
            email_channel, '_smtp_check', smtp or mock.MagicMock()
        ) as s:
            response = client_for(self.boss).post(
                reverse('crm_inbox_accounts'), {'address': address, 'password': 'pw-1234', **extra}, format='json'
            )
        return response, i, s

    def test_a_known_provider_needs_nothing_else(self):
        response, imap, smtp = self.attempt('moi@gmail.com')
        self.assertEqual(response.status_code, 201)
        acct = ChannelAccount.objects.get()
        self.assertEqual((acct.imap_host, acct.imap_port, acct.imap_ssl), ('imap.gmail.com', 993, True))
        self.assertEqual((acct.smtp_host, acct.smtp_port, acct.smtp_security), ('smtp.gmail.com', 465, 'ssl'))
        self.assertEqual(email_channel.password_of(acct), 'pw-1234')

    def test_outlook_uses_starttls_for_sending(self):
        self.attempt('moi@hotmail.fr')
        acct = ChannelAccount.objects.get()
        self.assertEqual((acct.smtp_host, acct.smtp_port, acct.smtp_security), ('smtp.office365.com', 587, 'starttls'))

    def test_the_domain_publishes_its_own_settings(self):
        with mock.patch.object(email_providers, '_http_get', side_effect=[None, AUTOCONFIG]):
            response, _, _ = self.attempt('ventes@entreprise.dz')
        self.assertEqual(response.status_code, 201)
        acct = ChannelAccount.objects.get()
        self.assertEqual((acct.imap_host, acct.smtp_host, acct.smtp_port), ('imap.entreprise.dz', 'smtp.entreprise.dz', 587))

    def test_likely_host_names_are_tried_when_nothing_is_published(self):
        imap = mock.MagicMock(side_effect=[OSError('down'), mock.MagicMock()])
        with mock.patch.object(email_providers, '_http_get', return_value=None), mock.patch.object(
            email_providers, '_resolves', side_effect=lambda h: h in ('imap.petite.dz', 'mail.petite.dz')
        ):
            response, imap_mock, smtp = self.attempt('a@petite.dz', imap=imap)
        self.assertEqual(response.status_code, 201)
        acct = ChannelAccount.objects.get()
        self.assertEqual(acct.imap_host, 'mail.petite.dz')

    def test_a_wrong_password_stops_at_the_first_server_and_offers_help(self):
        imap = mock.MagicMock(side_effect=imaplib.IMAP4.error('AUTHENTICATIONFAILED'))
        response, imap_mock, _ = self.attempt('moi@gmail.com', imap=imap)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'bad_credentials')
        self.assertIn('Adresse ou mot de passe refusé', response.data['error'])
        self.assertIn('apppasswords', response.data['help']['url'])
        self.assertEqual(imap_mock.call_count, 1)
        self.assertFalse(ChannelAccount.objects.exists())

    def test_a_wrong_sending_password_is_reported_the_same_way(self):
        import smtplib

        smtp = mock.MagicMock(side_effect=smtplib.SMTPAuthenticationError(535, b'no'))
        response, _, _ = self.attempt('moi@gmail.com', smtp=smtp)
        self.assertEqual(response.data['code'], 'bad_credentials')
        self.assertFalse(ChannelAccount.objects.exists())

    def test_when_nothing_is_found_the_advanced_settings_are_asked_for(self):
        with mock.patch.object(email_providers, '_http_get', return_value=None), mock.patch.object(
            email_providers, '_resolves', return_value=False
        ):
            response, imap, _ = self.attempt('a@introuvable.dz')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'needs_advanced')
        self.assertIn('Réglages avancés', response.data['error'])
        self.assertNotIn('IMAP', response.data['error'] + str(response.data.get('help')))
        imap.assert_not_called()

    def test_every_host_failing_to_answer_also_asks_for_the_advanced_settings(self):
        imap = mock.MagicMock(side_effect=OSError('down'))
        with mock.patch.object(email_providers, '_http_get', return_value=None), mock.patch.object(
            email_providers, '_resolves', return_value=True
        ):
            response, _, _ = self.attempt('a@muette.dz', imap=imap)
        self.assertEqual(response.data['code'], 'needs_advanced')

    @override_settings(CRM_EMAIL_ALLOW_PRIVATE_HOSTS=False)
    def test_a_domain_cannot_send_us_to_a_server_inside_our_network(self):
        evil = AUTOCONFIG.replace('imap.%EMAILDOMAIN%', '127.0.0.1').replace('smtp.%EMAILDOMAIN%', '10.0.0.8')
        with mock.patch.object(email_providers, '_http_get', return_value=evil), mock.patch.object(
            email_providers, '_resolves', return_value=False
        ):
            response, imap, smtp = self.attempt('a@piege.dz')
        self.assertEqual(response.data['code'], 'needs_advanced')
        imap.assert_not_called()
        smtp.assert_not_called()

    @override_settings(CRM_EMAIL_ALLOW_PRIVATE_HOSTS=False)
    def test_the_page_fetcher_refuses_internal_addresses(self):
        self.assertIsNone(email_providers._http_get('https://localhost/mail/config-v1.1.xml'))
        self.assertIsNone(email_providers._http_get('https://169.254.169.254/latest'))

    def test_advanced_settings_still_work_and_must_come_in_pairs(self):
        response, imap, smtp = self.attempt('ventes@boites.test', **{k: CONNECT[k] for k in ('imapHost', 'smtpHost')})
        self.assertEqual(response.status_code, 201)
        ChannelAccount.objects.all().delete()
        response, *_ = self.attempt('ventes@boites.test', imapHost='imap.boites.test')
        self.assertEqual(response.status_code, 400)

    def test_advanced_failures_say_which_side_failed_without_jargon(self):
        imap = mock.MagicMock(side_effect=OSError('down'))
        response, *_ = self.attempt('ventes@boites.test', imap=imap, **{k: CONNECT[k] for k in ('imapHost', 'smtpHost')})
        self.assertIn('Lecture des messages', response.data['error'])
        self.assertNotIn('IMAP', response.data['error'])

    def test_the_help_depends_on_the_address(self):
        client = client_for(self.boss)
        url = reverse('crm_inbox_account_detect')
        gmail = client.get(url, {'address': 'x@gmail.com'}).data
        self.assertEqual(gmail['provider'], 'Gmail')
        self.assertTrue(gmail['url'].startswith('https://myaccount.google.com'))
        self.assertGreaterEqual(len(gmail['steps']), 3)
        other = client.get(url, {'address': 'x@inconnu.dz'}).data
        self.assertIsNone(other['provider'])
        self.assertTrue(other['steps'])
        self.assertEqual(client_for(self.rep).get(url, {'address': 'x@gmail.com'}).status_code, 403)

    def test_the_autoconfig_reader_ignores_unsafe_or_incomplete_files(self):
        parse = email_providers.parse_autoconfig
        self.assertIsNone(parse('', 'a@x.dz'))
        self.assertIsNone(parse(AUTOCONFIG.replace('SSL', 'plain'), 'a@x.dz'))
        self.assertIsNone(parse('<!DOCTYPE x [<!ENTITY a "b">]><x/>', 'a@x.dz'))
        ok = parse(AUTOCONFIG, 'a@x.dz')
        self.assertEqual(ok['imap'], [('imap.x.dz', 993, True)])
        self.assertEqual(ok['smtp'], [('smtp.x.dz', 587, 'starttls')])


class MxDetectionTests(EmailBase):
    """Who runs a domain's mail, judged by its MX records (the DNS is simulated)."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache

        cache.clear()
        self.addCleanup(cache.clear)

    def connect_with_mx(self, address, mx, **extra):
        with mock.patch.object(email_providers, '_mx_lookup', return_value=mx), mock.patch.object(
            email_providers, '_http_get', return_value=None
        ), mock.patch.object(email_providers, '_resolves', return_value=False), mock.patch.object(
            email_channel, '_imap_connect', extra.pop('imap', mock.MagicMock())
        ) as imap, mock.patch.object(email_channel, '_smtp_check', mock.MagicMock()):
            response = client_for(self.boss).post(
                reverse('crm_inbox_accounts'), {'address': address, 'password': 'pw-1234'}, format='json'
            )
        return response, imap

    def test_google_workspace_on_a_custom_domain(self):
        response, _ = self.connect_with_mx('a@societe.dz', ['aspmx.l.google.com', 'alt1.aspmx.l.google.com'])
        self.assertEqual(response.status_code, 201)
        acct = ChannelAccount.objects.get()
        self.assertEqual((acct.imap_host, acct.smtp_host), ('imap.gmail.com', 'smtp.gmail.com'))

    def test_microsoft_365_ovh_and_zoho_eu(self):
        cases = [
            ('m@a.dz', ['a-dz.mail.protection.outlook.com'], 'outlook.office365.com', 'smtp.office365.com'),
            ('o@b.dz', ['mx1.mail.ovh.net', 'mx2.mail.ovh.net'], 'ssl0.ovh.net', 'ssl0.ovh.net'),
            ('z@c.dz', ['mx.zoho.eu'], 'imap.zoho.eu', 'smtp.zoho.eu'),
            ('p@d.dz', ['mx1.privateemail.com'], 'mail.privateemail.com', 'mail.privateemail.com'),
        ]
        for address, mx, imap_host, smtp_host in cases:
            ChannelAccount.objects.all().delete()
            response, _ = self.connect_with_mx(address, mx)
            self.assertEqual(response.status_code, 201, address)
            acct = ChannelAccount.objects.get()
            self.assertEqual((acct.imap_host, acct.smtp_host), (imap_host, smtp_host), address)

    def test_an_unknown_mail_host_falls_back_to_the_guesses_then_the_advanced_settings(self):
        response, imap = self.connect_with_mx('a@perso.dz', ['mx.hebergeur-inconnu.net'])
        self.assertEqual(response.data['code'], 'needs_advanced')
        imap.assert_not_called()

    def test_what_the_domain_publishes_beats_the_mx_guess(self):
        with mock.patch.object(email_providers, '_mx_lookup', return_value=['aspmx.l.google.com']), mock.patch.object(
            email_providers, '_http_get', side_effect=[AUTOCONFIG]
        ):
            found = email_providers.candidates('a@societe.dz')
        self.assertEqual(found['imap'][0][0], 'imap.societe.dz')

    def test_a_wrong_password_on_an_mx_detected_domain_gets_that_provider_help(self):
        imap = mock.MagicMock(side_effect=imaplib.IMAP4.error('AUTHENTICATIONFAILED'))
        response, _ = self.connect_with_mx('a@societe.dz', ['aspmx.l.google.com'], imap=imap)
        self.assertEqual(response.data['code'], 'bad_credentials')
        self.assertEqual(response.data['help']['provider'], 'Gmail')

    def test_the_help_route_recognises_such_a_domain(self):
        with mock.patch.object(email_providers, '_mx_lookup', return_value=['aspmx.l.google.com']) as lookup:
            url = reverse('crm_inbox_account_detect')
            first = client_for(self.boss).get(url, {'address': 'a@societe.dz'}).data
            client_for(self.boss).get(url, {'address': 'b@societe.dz'})
        self.assertEqual(first['provider'], 'Gmail')
        self.assertEqual(lookup.call_count, 1)

    def test_a_missing_library_or_a_failing_dns_is_not_an_error(self):
        import sys

        with mock.patch.dict(sys.modules, {'dns': None, 'dns.resolver': None}):
            self.assertEqual(email_providers._mx_lookup('societe.dz'), [])

        class Boom:
            class Resolver:
                timeout = lifetime = None

                def resolve(self, *a):
                    raise TimeoutError('slow')

        fake = mock.MagicMock(resolver=Boom)
        with mock.patch.dict(sys.modules, {'dns': fake, 'dns.resolver': Boom}):
            self.assertEqual(email_providers._mx_lookup('societe.dz'), [])

    def test_the_lookup_is_short_and_keeps_the_best_server_first(self):
        import sys

        class Record:
            def __init__(self, preference, exchange):
                self.preference, self.exchange = preference, exchange

        class Fake:
            class Resolver:
                timeout = lifetime = None
                last = None

                def __init__(self):
                    Fake.Resolver.last = self

                def resolve(self, domain, kind):
                    assert (domain, kind) == ('societe.dz', 'MX')
                    return [Record(20, 'b.google.com.'), Record(10, 'A.google.com.')]

        fake = mock.MagicMock(resolver=Fake)
        with mock.patch.dict(sys.modules, {'dns': fake, 'dns.resolver': Fake}):
            hosts = email_providers._mx_lookup('societe.dz')
        self.assertEqual(hosts, ['a.google.com', 'b.google.com'])
        self.assertLessEqual(Fake.Resolver.last.lifetime, 3)


class ThreadingTests(EmailBase):
    def test_a_reply_joins_its_thread_by_headers(self):
        acct = self.mailbox()
        self.receive(acct, msg_id='<a1@x>')
        self.receive(acct, subject='Tout autre objet', msg_id='<a2@x>', reply_to='<a1@x>')
        self.receive(acct, subject='Encore autre', msg_id='<a3@x>', references='<zz@x> <a1@x>')
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(ChannelMessage.objects.count(), 3)

    def test_the_same_subject_from_someone_else_is_never_merged(self):
        acct = self.mailbox()
        self.receive(acct, msg_id='<a1@x>')
        self.receive(acct, sender='autre@exemple.test', msg_id='<b1@x>')
        self.assertEqual(Conversation.objects.count(), 2)

    def test_same_person_same_subject_without_headers_joins_as_a_fallback(self):
        acct = self.mailbox()
        self.receive(acct, msg_id='<a1@x>')
        self.receive(acct, subject='RE: Devis cartons', msg_id='<a2@x>')
        self.assertEqual(Conversation.objects.count(), 1)
        self.receive(acct, subject='Autre sujet', msg_id='<a3@x>')
        self.assertEqual(Conversation.objects.count(), 2)

    def test_the_same_e_mail_twice_is_stored_once(self):
        acct = self.mailbox()
        self.assertIsNotNone(self.receive(acct))
        self.assertIsNone(self.receive(acct))
        self.assertEqual(ChannelMessage.objects.count(), 1)

    def test_our_own_copies_are_not_customer_messages(self):
        acct = self.mailbox()
        self.assertIsNone(self.receive(acct, sender='ventes@boites.test'))
        self.assertFalse(Conversation.objects.exists())

    def test_html_only_mail_is_shown_as_text(self):
        acct = self.mailbox()
        self.receive(acct, html='<p>Bonjour <b>vous</b><script>alert(1)</script></p>')
        body = ChannelMessage.objects.get().body
        self.assertIn('Bonjour', body)
        self.assertNotIn('<p>', body)

    def test_a_mailbox_owned_by_a_representative_assigns_to_them(self):
        acct = self.mailbox(ownerUserId=self.rep.pk)
        self.receive(acct)
        self.assertEqual(Conversation.objects.get().assigned_to, self.rep)
        self.assertEqual(client_for(self.rep).get(reverse('crm_inbox')).data['results'][0]['channel'], 'email')
        self.assertEqual(client_for(self.rep2).get(reverse('crm_inbox')).data['results'], [])

    def test_a_reply_reopens_a_resolved_conversation(self):
        acct = self.mailbox()
        self.receive(acct, msg_id='<a1@x>')
        Conversation.objects.update(status='resolved')
        self.receive(acct, msg_id='<a2@x>', reply_to='<a1@x>')
        self.assertEqual(Conversation.objects.get().status, 'open')


class AttachmentTests(EmailBase):
    def test_allowed_files_are_stored_privately_and_others_are_dropped(self):
        acct = self.mailbox()
        self.receive(
            acct,
            attach=[
                ('../../devis final.pdf', 'application/pdf', b'%PDF-1.4 test'),
                ('virus.exe', 'application/x-msdownload', b'MZ'),
                ('page.html', 'text/html', b'<script>1</script>'),
            ],
        )
        names = list(ChannelAttachment.objects.values_list('filename', flat=True))
        self.assertEqual(len(names), 1)
        self.assertNotIn('/', names[0])
        self.assertNotIn('..', names[0])

    def test_download_is_checked_against_the_conversation(self):
        acct = self.mailbox(ownerUserId=self.rep.pk)
        self.receive(acct, attach=[('devis.pdf', 'application/pdf', b'%PDF-1.4 test')])
        att = ChannelAttachment.objects.get()
        url = reverse('crm_inbox_attachment', args=[att.pk])
        ok = client_for(self.rep).get(url)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok['X-Content-Type-Options'], 'nosniff')
        self.assertIn('attachment', ok['Content-Disposition'])
        self.assertEqual(b''.join(ok.streaming_content), b'%PDF-1.4 test')
        self.assertEqual(client_for(self.boss).get(url).status_code, 200)
        self.assertEqual(client_for(self.rep2).get(url).status_code, 404)
        self.assertEqual(client_for(self.rival).get(url).status_code, 404)
        with self.assertRaises(ValueError):
            att.file.url


class SyncTests(EmailBase):
    def test_first_sync_is_silent_then_new_mail_alerts_the_team(self):
        acct = self.mailbox()
        with mock.patch.object(email_channel, 'fetch_new', return_value=(7, [(5, mail(msg_id='<a1@x>'))])):
            self.assertEqual(email_channel.sync_account(acct), 1)
        self.assertFalse(Notification.objects.exists())
        acct.refresh_from_db()
        self.assertEqual((acct.last_uid, acct.uidvalidity, acct.status), (5, 7, 'connected'))
        with mock.patch.object(
            email_channel, 'fetch_new', return_value=(7, [(6, mail(sender='b@exemple.test', msg_id='<b1@x>'))])
        ):
            email_channel.sync_account(acct)
        self.assertEqual(Notification.objects.filter(recipient=self.boss, kind='new_message').count(), 1)

    def test_a_failing_server_is_shown_once_and_recovers(self):
        acct = self.mailbox()
        with mock.patch.object(email_channel, 'fetch_new', side_effect=TimeoutError('x app-password-123')):
            email_channel.sync_account(acct)
            email_channel.sync_account(acct)
        acct.refresh_from_db()
        self.assertEqual(acct.status, 'error')
        self.assertNotIn('app-password-123', acct.last_error)
        self.assertEqual(Notification.objects.filter(kind='sync_failed').count(), 1)
        with mock.patch.object(email_channel, 'fetch_new', return_value=(1, [])):
            email_channel.sync_account(acct)
        acct.refresh_from_db()
        self.assertEqual((acct.status, acct.last_error), ('connected', ''))

    def test_one_broken_e_mail_does_not_block_the_next(self):
        acct = self.mailbox()
        found = [(1, b'\xff\xfe not a mail'), (2, mail(msg_id='<ok@x>'))]
        with mock.patch.object(email_channel, 'fetch_new', return_value=(1, found)):
            email_channel.sync_account(acct)
        self.assertTrue(ChannelMessage.objects.filter(message_id='<ok@x>').exists())

    def test_the_imap_reader_asks_only_for_new_mail(self):
        acct = self.mailbox()
        acct.last_uid, acct.uidvalidity = 10, 3
        raw = mail(msg_id='<imap@x>')

        class FakeImap:
            calls = []

            def login(self, *a):
                return 'OK', []

            def select(self, box, readonly=False):
                assert readonly and box == 'INBOX'
                return 'OK', [b'1']

            def response(self, name):
                return name, [b'3']

            def uid(self, command, *args):
                FakeImap.calls.append((command, args))
                if command == 'SEARCH':
                    return 'OK', [b'9 10 11 12']
                return 'OK', [(b'1 (UID 11)', raw), b')']

            def logout(self):
                return 'BYE', []

        with mock.patch.object(email_channel, '_imap_connect', return_value=FakeImap()):
            validity, found = email_channel.fetch_new(acct, 'x')
        self.assertEqual(validity, 3)
        self.assertEqual([uid for uid, _ in found], [11, 12])
        self.assertEqual(FakeImap.calls[0], ('SEARCH', (None, 'UID', '11:*')))
        self.assertIn('BODY.PEEK', FakeImap.calls[1][1][1])

    def test_a_changed_uidvalidity_restarts_from_the_recent_mail(self):
        acct = self.mailbox()
        acct.last_uid, acct.uidvalidity = 500, 1

        class FakeImap:
            def select(self, *a, **k):
                return 'OK', [b'1']

            def response(self, name):
                return name, [b'2']

            def uid(self, command, *args):
                self.search = args
                return 'OK', [b'']

            def logout(self):
                pass

        fake = FakeImap()
        with mock.patch.object(email_channel, '_imap_connect', return_value=fake):
            email_channel.fetch_new(acct, 'x')
        self.assertEqual(fake.search[1], 'SINCE')


class SendTests(EmailBase):
    def open_thread(self):
        acct = self.mailbox()
        self.receive(acct, msg_id='<a1@x>', references='<root@x>')
        return Conversation.objects.get()

    def test_a_reply_keeps_the_thread_and_adds_the_signature(self):
        conversation = self.open_thread()
        with mock.patch.object(email_channel, 'smtp_send') as send:
            response = client_for(self.boss).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Voici le devis.'}, format='json'
            )
        self.assertEqual(response.status_code, 201)
        sent = send.call_args.args[2]
        self.assertEqual(sent['To'], 'client@exemple.test')
        self.assertEqual(sent['Subject'], 'Re: Devis cartons')
        self.assertEqual(sent['In-Reply-To'], '<a1@x>')
        self.assertEqual(sent['References'], '<root@x> <a1@x>')
        self.assertIn('ventes@boites.test', sent['From'])
        text = sent.get_content()
        self.assertIn('Voici le devis.', text)
        self.assertIn('Cordialement, Boîtes Co', text)
        conversation.refresh_from_db()
        self.assertEqual(conversation.status, 'pending')
        out = ChannelMessage.objects.get(direction='out')
        entries = response.data['entries']
        self.assertEqual([e['direction'] for e in entries if e['type'] == 'message'], ['inbound', 'outbound'])
        self.assertEqual(out.sent_by, self.boss)

    def test_a_failed_send_stores_nothing_and_says_so(self):
        conversation = self.open_thread()
        with mock.patch.object(email_channel, 'smtp_send', side_effect=OSError('boom app-password-123')):
            response = client_for(self.boss).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Bonjour'}, format='json'
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn('n’a pas été envoyé', response.data['error'])
        self.assertNotIn('app-password-123', str(response.data))
        self.assertFalse(ChannelMessage.objects.filter(direction='out').exists())
        conversation.refresh_from_db()
        self.assertEqual(conversation.status, 'open')

    def test_a_disconnected_mailbox_cannot_send(self):
        conversation = self.open_thread()
        email_channel.disconnect_account(conversation.channel_account)
        with mock.patch.object(email_channel, 'smtp_send') as send:
            response = client_for(self.boss).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Bonjour'}, format='json'
            )
        self.assertEqual(response.status_code, 400)
        send.assert_not_called()
        detail = client_for(self.boss).get(reverse('crm_inbox_detail', args=[conversation.pk]))
        self.assertFalse(detail.data['canReply'])

    def test_headers_cannot_be_injected_through_names_or_subjects(self):
        acct = self.mailbox()
        raw = mail(msg_id='<inj@x>').replace(
            b'Subject: Devis cartons', b'Subject: =?utf-8?q?Devis=0D=0ABcc=3A_espion=40x.test?='
        )
        email_channel.ingest(acct, raw)
        conversation = Conversation.objects.get()
        self.assertNotIn('\n', conversation.subject)
        self.boss.first_name = 'Chef\r\nBcc: espion@x.test'
        self.boss.save()
        with mock.patch.object(email_channel, 'smtp_send') as send:
            client_for(self.boss).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Ok'}, format='json'
            )
        sent = send.call_args.args[2]
        self.assertIsNone(sent['Bcc'])
        self.assertEqual(len(sent.get_all('From')), 1)

    def test_internal_notes_never_reach_the_customer(self):
        conversation = self.open_thread()
        client_for(self.boss).post(
            reverse('crm_inbox_notes', args=[conversation.pk]), {'body': 'NOTE-SECRETE', 'mentions': []}, format='json'
        )
        with mock.patch.object(email_channel, 'smtp_send') as send:
            client_for(self.boss).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Bonjour'}, format='json'
            )
        sent = send.call_args.args[2]
        self.assertNotIn('NOTE-SECRETE', sent.as_string())
        self.assertEqual(InternalNote.objects.count(), 1)
        self.assertFalse(ChannelMessage.objects.filter(body__contains='NOTE-SECRETE').exists())

    def test_a_representative_replies_only_on_their_conversation(self):
        conversation = self.open_thread()
        with mock.patch.object(email_channel, 'smtp_send') as send:
            denied = client_for(self.rep).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'x'}, format='json'
            )
            self.assertEqual(denied.status_code, 404)
            send.assert_not_called()
            conversation.assigned_to = self.rep
            conversation.save()
            allowed = client_for(self.rep).post(
                reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'x'}, format='json'
            )
        self.assertEqual(allowed.status_code, 201)


class InboxIntegrationTests(EmailBase):
    def test_email_shows_in_the_inbox_with_unread_and_read_on_open(self):
        acct = self.mailbox()
        self.receive(acct, body='Bonjour, un devis svp')
        listing = client_for(self.boss).get(reverse('crm_inbox')).data
        row = listing['results'][0]
        self.assertEqual((row['channel'], row['kind'], row['unread']), ('email', 'email', 1))
        self.assertEqual(row['title'], 'Devis cartons')
        self.assertEqual(row['customer'], 'Karim')
        self.assertIn('devis svp', row['preview'])
        detail = client_for(self.boss).get(reverse('crm_inbox_detail', args=[row['id']])).data
        self.assertTrue(detail['canReply'])
        self.assertEqual(client_for(self.boss).get(reverse('crm_inbox')).data['unreadTotal'], 0)
        found = client_for(self.boss).get(reverse('crm_inbox'), {'search': 'cartons'}).data['results']
        self.assertEqual(len(found), 1)
        by_address = client_for(self.boss).get(reverse('crm_inbox'), {'search': 'exemple.test'}).data['results']
        self.assertEqual(by_address, [])

    def test_another_supplier_sees_none_of_it(self):
        acct = self.mailbox()
        self.receive(acct)
        conversation = Conversation.objects.get()
        self.assertEqual(client_for(self.rival).get(reverse('crm_inbox')).data['results'], [])
        self.assertEqual(client_for(self.rival).get(reverse('crm_inbox_detail', args=[conversation.pk])).status_code, 404)
        self.assertEqual(
            client_for(self.rival).post(reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'x'}, format='json').status_code,
            404,
        )

    def test_the_sync_command_reads_every_connected_mailbox(self):
        from django.core.management import call_command

        acct = self.mailbox()
        disabled = ChannelAccount.objects.create(
            supplier=self.other, address='x@sacs.test', username='x', imap_host='i', smtp_host='s', status='disabled'
        )
        with mock.patch.object(email_channel, 'fetch_new', return_value=(1, [(1, mail())])) as fetch:
            call_command('crm_email_sync')
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(ChannelMessage.objects.count(), 1)
        self.assertIsNone(disabled.last_sync_at)
