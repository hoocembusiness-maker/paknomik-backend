from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crm import email_alerts, inbox
from crm.access import member_for
from crm.models import Notification, SupplierMember
from crm.tests import client_for
from crm.tests_inbox import InboxBase


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    FRONTEND_URL='https://paknomik.test',
)
class EmailAlertTests(InboxBase):
    def setUp(self):
        super().setUp()
        self.boss.email = 'chef@s.test'
        self.boss.save()
        self.member = member_for(self.boss)
        self.member.notify_email = True
        self.member.save()
        mail.outbox.clear()

    def buyer_says(self, text='Mon numéro est 0555 12 34 56, prix du carton ?'):
        message = self.say(text)
        inbox.message_saved(message)
        return message

    def test_off_by_default_and_prefs_api(self):
        rep = SupplierMember.objects.get(user=self.rep)
        self.assertFalse(rep.notify_email)
        client = client_for(self.boss)
        url = reverse('crm_notify_prefs')
        self.assertTrue(client.get(url).json()['email'])
        self.assertEqual(client.patch(url, {'email': False}, format='json').status_code, 200)
        self.member.refresh_from_db()
        self.assertFalse(self.member.notify_email)
        self.assertEqual(client.patch(url, {'email': 'oui'}, format='json').status_code, 400)
        # Someone else's choice is untouched.
        client_for(self.rep).patch(url, {'email': True}, format='json')
        rep.refresh_from_db()
        self.member.refresh_from_db()
        self.assertTrue(rep.notify_email)
        self.assertFalse(self.member.notify_email)

    def test_no_mail_when_option_off(self):
        self.member.notify_email = False
        self.member.save()
        self.buyer_says()
        self.assertEqual(mail.outbox, [])

    def test_mail_has_link_but_no_content_or_contact(self):
        self.buyer_says()
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ['chef@s.test'])
        text = sent.subject + sent.body
        self.assertIn('https://paknomik.test/supplier/inbox?c=', sent.body)
        for secret in ('0555', 'carton', 'Acheteur SARL', self.buyer.email, 'acheteur'):
            self.assertNotIn(secret, text)

    def test_burst_gives_one_mail_then_one_digest(self):
        for _ in range(4):
            self.buyer_says()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(email_alerts.send_pending(), 0)  # too soon
        later = timezone.now() + timedelta(minutes=11)
        self.assertEqual(email_alerts.send_pending(later), 1)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('3 nouvelles alertes', mail.outbox[1].subject)
        # Never twice.
        self.assertEqual(email_alerts.send_pending(later + timedelta(minutes=20)), 0)
        self.assertEqual(len(mail.outbox), 2)

    def test_read_alert_is_not_mailed(self):
        self.buyer_says()
        self.buyer_says()
        Notification.objects.filter(recipient=self.boss, emailed_at__isnull=True).update(
            read_at=timezone.now()
        )
        self.assertEqual(email_alerts.send_pending(timezone.now() + timedelta(minutes=11)), 0)

    def test_old_alerts_are_not_mailed(self):
        self.buyer_says()
        self.buyer_says()
        far = timezone.now() + timedelta(hours=5)
        self.assertEqual(email_alerts.send_pending(far), 0)

    def test_sales_rep_only_gets_own_conversations(self):
        rep = SupplierMember.objects.get(user=self.rep)
        rep.notify_email = True
        rep.save()
        self.rep.email = 'v@s.test'
        self.rep.save()
        conversation = self.conversation()
        mail.outbox.clear()
        self.assign(conversation, self.rep)
        self.assertEqual([m.to for m in mail.outbox], [['v@s.test']])
        self.assertIn(f'?c={conversation.pk}', mail.outbox[0].body)

    def test_unanswered_reminder_is_mailed(self):
        self.say('Toujours là ?')
        inbox.sync_supplier(self.supplier)
        mail.outbox.clear()
        Notification.objects.all().delete()
        old = timezone.now() - timedelta(hours=30)
        from crm.models import Conversation

        Conversation.objects.update(last_inbound_at=old, last_message_at=old)
        self.member.last_digest_at = None
        self.member.save()
        self.assertEqual(inbox.notify_unanswered(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('en attente de réponse', mail.outbox[0].body)

    def test_failing_mail_server_blocks_nothing_and_never_repeats(self):
        with override_settings(EMAIL_BACKEND='crm.tests_email_alerts.BrokenBackend'):
            self.buyer_says()  # must not raise
        self.assertEqual(
            Notification.objects.filter(recipient=self.boss, emailed_at__isnull=True).count(), 0
        )

    def test_extension_point_can_refuse(self):
        original = email_alerts.can_receive
        email_alerts.can_receive = lambda member, kind: False
        try:
            self.buyer_says()
        finally:
            email_alerts.can_receive = original
        self.assertEqual(mail.outbox, [])
        self.assertTrue(email_alerts.can_receive(self.member, 'new_message'))


from django.core.mail.backends.base import BaseEmailBackend  # noqa: E402


class BrokenBackend(BaseEmailBackend):
    def send_messages(self, messages):
        raise OSError('down')
