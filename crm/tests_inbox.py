from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from crm import inbox
from crm.models import Conversation, InternalNote, Notification, SupplierMember
from crm.tests import account, client_for
from user.models import AuditLog, CrmContact, Message, RFQRequest, Supplier


class InboxBase(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(company_name='Boîtes Co', email='b@s.test')
        self.other = Supplier.objects.create(company_name='Sacs Co', email='s@s.test')
        self.boss = account('chef', supplier=self.supplier, first_name='Chef')
        self.rival = account('rival', supplier=self.other)
        self.rep = account('vendeur', first_name='Vendeur')
        self.rep2 = account('vendeur2', first_name='Autre')
        for rep in (self.rep, self.rep2):
            SupplierMember.objects.create(supplier=self.supplier, user=rep, role='commercial')
        self.buyer = account('acheteur', company_name='Acheteur SARL')

    def say(self, text, supplier=None, buyer=None, sender=None):
        buyer = buyer or self.buyer
        return Message.objects.create(
            supplier=supplier or self.supplier, buyer=buyer, sender=sender or buyer, content=text
        )

    def conversation(self, text='Bonjour'):
        self.say(text)
        inbox.sync_supplier(self.supplier)
        return Conversation.objects.get(supplier=self.supplier, kind='direct')

    def detail(self, user, pk):
        return client_for(user).get(reverse('crm_inbox_detail', args=[pk]))

    def assign(self, conversation, user):
        return client_for(self.boss).post(
            reverse('crm_inbox_assign', args=[conversation.pk]),
            {'userId': user.pk if user else None},
            format='json',
        )


class VisibilityTests(InboxBase):
    def test_messages_and_quote_requests_become_conversations(self):
        self.say('Bonjour')
        RFQRequest.objects.create(
            supplier=self.supplier, buyer=self.buyer, name='Acheteur', message='Devis svp'
        )
        response = client_for(self.boss).get(reverse('crm_inbox'))
        self.assertEqual(response.status_code, 200)
        kinds = sorted(r['kind'] for r in response.data['results'])
        self.assertEqual(kinds, ['direct', 'rfq'])
        self.assertEqual(response.data['unreadTotal'], 2)

    def test_another_supplier_sees_and_opens_nothing(self):
        conversation = self.conversation()
        self.assertEqual(client_for(self.rival).get(reverse('crm_inbox')).data['results'], [])
        self.assertEqual(self.detail(self.rival, conversation.pk).status_code, 404)
        for name in ('crm_inbox_reply', 'crm_inbox_assign', 'crm_inbox_notes'):
            response = client_for(self.rival).post(
                reverse(name, args=[conversation.pk]), {'content': 'x', 'body': 'x'}, format='json'
            )
            self.assertIn(response.status_code, (403, 404), name)

    def test_a_representative_sees_only_what_is_assigned_to_them(self):
        conversation = self.conversation()
        self.assertEqual(client_for(self.rep).get(reverse('crm_inbox')).data['results'], [])
        self.assertEqual(self.detail(self.rep, conversation.pk).status_code, 404)
        self.assertEqual(self.assign(conversation, self.rep).status_code, 200)
        self.assertEqual(len(client_for(self.rep).get(reverse('crm_inbox')).data['results']), 1)
        self.assertEqual(self.detail(self.rep, conversation.pk).status_code, 200)
        self.assertEqual(self.detail(self.rep2, conversation.pk).status_code, 404)

    def test_an_account_outside_any_team_is_refused(self):
        self.assertEqual(client_for(self.buyer).get(reverse('crm_inbox')).status_code, 403)
        self.assertEqual(client_for().get(reverse('crm_inbox')).status_code, 401)


class AssignmentTests(InboxBase):
    def test_only_a_manager_assigns(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        response = client_for(self.rep).post(
            reverse('crm_inbox_assign', args=[conversation.pk]),
            {'userId': self.rep2.pk},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_the_assignee_must_belong_to_the_team(self):
        conversation = self.conversation()
        self.assertEqual(self.assign(conversation, self.rival).status_code, 400)
        conversation.refresh_from_db()
        self.assertIsNone(conversation.assigned_to_id)

    def test_assigning_keeps_a_history_an_alert_and_an_audit_line(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        self.assign(conversation, self.rep2)
        self.assign(conversation, None)
        changes = list(conversation.assignments.values_list('to_user_id', flat=True))
        self.assertEqual(changes, [self.rep.pk, self.rep2.pk, None])
        self.assertTrue(
            Notification.objects.filter(recipient=self.rep, kind='assigned').exists()
        )
        self.assertEqual(AuditLog.objects.filter(action='inbox.assign').count(), 3)
        texts = [e['text'] for e in self.detail(self.boss, conversation.pk).data['entries'] if e['type'] == 'activity']
        self.assertEqual(len(texts), 3)


class ReplyTests(InboxBase):
    def test_a_reply_reaches_the_buyer_and_waits_for_them(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        response = client_for(self.rep).post(
            reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Bien reçu'}, format='json'
        )
        self.assertEqual(response.status_code, 201)
        sent = Message.objects.filter(buyer=self.buyer).order_by('-pk').first()
        self.assertEqual((sent.content, sent.sender_id), ('Bien reçu', self.rep.pk))
        self.assertFalse(sent.read_by_buyer)
        conversation.refresh_from_db()
        self.assertEqual(conversation.status, 'pending')

    def test_an_empty_reply_is_refused(self):
        conversation = self.conversation()
        response = client_for(self.boss).post(
            reverse('crm_inbox_reply', args=[conversation.pk]), {'content': '  '}, format='json'
        )
        self.assertEqual(response.status_code, 400)

    def test_a_quote_request_is_answered_elsewhere(self):
        rfq = RFQRequest.objects.create(
            supplier=self.supplier, buyer=self.buyer, name='A', message='Devis'
        )
        inbox.sync_supplier(self.supplier)
        conversation = Conversation.objects.get(rfq=rfq)
        detail = self.detail(self.boss, conversation.pk)
        self.assertFalse(detail.data['canReply'])
        response = client_for(self.boss).post(
            reverse('crm_inbox_reply', args=[conversation.pk]), {'content': 'Ok'}, format='json'
        )
        self.assertEqual(response.status_code, 400)

    def test_a_new_customer_message_reopens_a_resolved_conversation(self):
        conversation = self.conversation()
        client_for(self.boss).patch(
            reverse('crm_inbox_detail', args=[conversation.pk]), {'status': 'resolved'}, format='json'
        )
        self.say('Encore une question')
        inbox.sync_supplier(self.supplier)
        conversation.refresh_from_db()
        self.assertEqual(conversation.status, 'open')


class NoteTests(InboxBase):
    def note(self, user, conversation, **body):
        return client_for(user).post(
            reverse('crm_inbox_notes', args=[conversation.pk]), body, format='json'
        )

    def test_a_note_is_never_a_message_to_the_customer(self):
        conversation = self.conversation()
        self.assertEqual(self.note(self.boss, conversation, body='Client difficile').status_code, 201)
        self.assertEqual(InternalNote.objects.count(), 1)
        self.assertFalse(Message.objects.filter(content__contains='difficile').exists())
        self.assertEqual(Message.objects.filter(buyer=self.buyer).count(), 1)
        # The buyer's own view of the exchange contains no note.
        buyer_view = client_for(self.buyer).get(
            reverse('api_buyer_supplier_messages', args=[self.supplier.pk])
        )
        self.assertEqual(buyer_view.status_code, 200)
        self.assertIn('Bonjour', str(buyer_view.data))
        self.assertNotIn('difficile', str(buyer_view.data))

    def test_a_mention_alerts_the_person_and_only_reachable_people_can_be_mentioned(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        self.assertEqual(
            self.note(self.rep, conversation, body='Voir avec Chef', mentions=[self.boss.pk]).status_code,
            201,
        )
        self.assertTrue(Notification.objects.filter(recipient=self.boss, kind='mention').exists())
        refused = self.note(self.rep, conversation, body='Avis ?', mentions=[self.rep2.pk])
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(InternalNote.objects.count(), 1)

    def test_an_empty_note_is_refused(self):
        conversation = self.conversation()
        self.assertEqual(self.note(self.boss, conversation, body=' ').status_code, 400)


class AlertTests(InboxBase):
    def test_a_new_message_alerts_the_managers_until_someone_is_in_charge(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.say('Premier message')
        self.assertEqual(
            list(Notification.objects.filter(kind='new_message').values_list('recipient_id', flat=True)),
            [self.boss.pk],
        )
        conversation = Conversation.objects.get()
        self.assign(conversation, self.rep)
        with self.captureOnCommitCallbacks(execute=True):
            self.say('Deuxième message')
        recipients = set(
            Notification.objects.filter(kind='new_message').values_list('recipient_id', flat=True)
        )
        self.assertEqual(recipients, {self.boss.pk, self.rep.pk})

    def test_a_new_quote_request_alerts_the_managers(self):
        with self.captureOnCommitCallbacks(execute=True):
            RFQRequest.objects.create(
                supplier=self.supplier, buyer=self.buyer, name='A', message='Devis'
            )
        self.assertTrue(Notification.objects.filter(recipient=self.boss, kind='new_rfq').exists())

    def test_nothing_leaks_to_another_supplier(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.say('Bonjour')
        self.assertFalse(Notification.objects.filter(recipient=self.rival).exists())
        self.assertEqual(client_for(self.rival).get(reverse('crm_notifications')).status_code, 200)
        self.assertEqual(client_for(self.rival).get(reverse('crm_notifications')).data['results'], [])

    def test_a_customer_left_waiting_is_flagged_once_a_day(self):
        conversation = self.conversation()
        Conversation.objects.filter(pk=conversation.pk).update(
            last_inbound_at=timezone.now() - timedelta(hours=30),
            last_message_at=timezone.now() - timedelta(hours=30),
        )
        self.assertEqual(inbox.notify_unanswered(), 1)
        self.assertEqual(inbox.notify_unanswered(), 0)
        self.assertEqual(Notification.objects.filter(kind='unanswered').count(), 1)

    def test_an_answered_customer_is_not_flagged(self):
        conversation = self.conversation()
        Conversation.objects.filter(pk=conversation.pk).update(
            last_inbound_at=timezone.now() - timedelta(hours=30),
            last_message_at=timezone.now() - timedelta(hours=2),
        )
        self.assertEqual(inbox.notify_unanswered(), 0)

    def test_notifications_are_read_by_their_owner_only(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.say('Bonjour')
        listing = client_for(self.boss).get(reverse('crm_notifications'))
        self.assertEqual(listing.data['unread'], 1)
        client_for(self.rep).post(reverse('crm_notifications'), {'all': True}, format='json')
        self.assertEqual(client_for(self.boss).get(reverse('crm_notifications')).data['unread'], 1)
        client_for(self.boss).post(reverse('crm_notifications'), {'all': True}, format='json')
        self.assertEqual(client_for(self.boss).get(reverse('crm_notifications')).data['unread'], 0)

    def test_an_external_adapter_receives_alerts_and_cannot_break_them(self):
        from crm import notifications

        seen = []

        def broken(rows):
            raise RuntimeError('boom')

        notifications.register(broken)
        notifications.register(seen.append)
        try:
            with self.captureOnCommitCallbacks(execute=True):
                self.say('Bonjour')
        finally:
            notifications._adapters.clear()
        self.assertEqual(len(seen), 1)
        self.assertEqual(Notification.objects.count(), 1)


class ReadingTests(InboxBase):
    def test_opening_a_conversation_reads_it(self):
        conversation = self.conversation()
        self.assertEqual(client_for(self.boss).get(reverse('crm_inbox')).data['unreadTotal'], 1)
        self.detail(self.boss, conversation.pk)
        self.assertEqual(client_for(self.boss).get(reverse('crm_inbox')).data['unreadTotal'], 0)

    def test_a_manager_looking_over_a_colleague_does_not_read_for_them(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        self.detail(self.boss, conversation.pk)
        self.assertEqual(client_for(self.rep).get(reverse('crm_inbox')).data['unreadTotal'], 1)
        self.detail(self.rep, conversation.pk)
        self.assertEqual(client_for(self.rep).get(reverse('crm_inbox')).data['unreadTotal'], 0)

    def test_search_finds_names_and_text_but_not_a_masked_address(self):
        self.conversation('Je cherche des boîtes pliantes')
        inbox_url = reverse('crm_inbox')
        found = lambda term: client_for(self.boss).get(inbox_url, {'search': term}).data['results']
        self.assertEqual(len(found('pliantes')), 1)
        self.assertEqual(len(found('Acheteur SARL')), 1)
        self.assertEqual(found('acheteur@example.com'), [])
        self.assertEqual(found('introuvable'), [])

    def test_filters(self):
        conversation = self.conversation()
        self.assign(conversation, self.rep)
        get = lambda **q: client_for(self.boss).get(reverse('crm_inbox'), q).data['results']
        self.assertEqual(len(get(assigned='me')), 0)
        self.assertEqual(len(get(assigned=self.rep.pk)), 1)
        self.assertEqual(len(get(assigned='none')), 0)
        self.assertEqual(len(get(kind='rfq')), 0)
        self.assertEqual(len(get(status='resolved')), 0)
        self.assertEqual(len(get(unread='1')), 1)


class CustomerCardTests(InboxBase):
    def test_the_sidebar_masks_what_the_crm_masks(self):
        from user import crm

        conversation = self.conversation()
        crm.sync_from_favorite(self.supplier, self.buyer)
        card = self.detail(self.boss, conversation.pk).data['customerCard']
        self.assertTrue(card['inCrm'])
        self.assertTrue(card['contact']['masked'])
        self.assertEqual(card['contact']['email'], '')
        self.assertNotIn(self.buyer.email, str(card))

    def test_a_buyer_without_a_crm_card_shows_only_a_name(self):
        conversation = self.conversation()
        self.assertFalse(CrmContact.objects.exists())
        card = self.detail(self.boss, conversation.pk).data['customerCard']
        self.assertFalse(card['inCrm'])
        self.assertEqual(card['name'], 'Acheteur SARL')
        self.assertNotIn(self.buyer.email, str(card))

    def test_a_quote_request_shows_the_details_typed_into_it(self):
        RFQRequest.objects.create(
            supplier=self.supplier, buyer=self.buyer, name='Karim', email='k@client.test', message='Devis'
        )
        inbox.sync_supplier(self.supplier)
        conversation = Conversation.objects.get(kind='rfq')
        card = self.detail(self.boss, conversation.pk).data['customerCard']
        self.assertEqual(card['requestContact']['email'], 'k@client.test')


class ChannelTests(InboxBase):
    def test_only_paknomik_is_connected(self):
        rows = client_for(self.boss).get(reverse('crm_inbox_channels')).data['results']
        states = {r['channel']: r['status'] for r in rows}
        self.assertEqual(states['paknomik'], 'connected')
        for channel in ('email', 'whatsapp', 'messenger', 'instagram'):
            self.assertEqual(states[channel], 'not_connected', channel)


class SalesSpaceTests(InboxBase):
    def test_a_sales_rep_cannot_become_a_supplier(self):
        client = client_for(self.rep)
        self.assertEqual(client.get(reverse('api_buyer_upgrade_supplier')).status_code, 403)
        response = client.post(
            reverse('api_buyer_upgrade_supplier'), {'companyName': 'Mon Sarl'}, format='json'
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'sales_rep')
        self.rep.refresh_from_db()
        self.assertIsNone(self.rep.supplier_id)
        self.assertFalse(Supplier.objects.filter(company_name='Mon Sarl').exists())

    def test_an_ordinary_buyer_still_can(self):
        response = client_for(self.buyer).get(reverse('api_buyer_upgrade_supplier'))
        self.assertEqual(response.status_code, 200)

    def test_a_disabled_rep_is_an_ordinary_account_again(self):
        SupplierMember.objects.filter(user=self.rep).update(status='disabled')
        self.assertEqual(client_for(self.rep).get(reverse('api_buyer_upgrade_supplier')).status_code, 200)

    def test_the_account_says_whether_it_is_a_sales_rep(self):
        from user.api.views import _auth_payload

        self.assertTrue(_auth_payload(self.rep)['user']['isSalesRep'])
        self.assertFalse(_auth_payload(self.boss)['user']['isSalesRep'])
        self.assertFalse(_auth_payload(self.buyer)['user']['isSalesRep'])
        me = client_for(self.rep).get(reverse('crm_me')).data
        self.assertTrue(me['isSalesRep'])
        self.assertFalse(client_for(self.boss).get(reverse('crm_me')).data['isSalesRep'])
