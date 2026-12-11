from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from buyer_space.models import BuyerAccount, ServiceRequest, ServiceRequestMessage
from communication_hub.models import Conversation, HubEntry
from pakmedia.models import Comment, Post, PrivateMessage, PrivateThread
from user import rbac
from user.contact_models import ContactMessage
from user.models import (
    AuditLog,
    BuyerFavoriteSupplier,
    Category,
    Message,
    Order,
    OrderStatusEvent,
    PlatformRole,
    Product,
    RFQRequest,
    Supplier,
    SupportConversation,
    SupportMessage,
)

User = get_user_model()

BASE = '/api/admin/hub'


def make_user(name, **extra):
    return User.objects.create_user(
        username=name, email=f'{name}@example.com', password='x', first_name=name, **extra
    )


def client_for(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user)
    return client


class Base(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(company_name='Boîtes Co', email='b@s.test')
        self.supplier_user = make_user('vendeur', supplier=self.supplier)
        self.buyer = make_user('acheteur')
        rbac.seed_roles()
        self.agent = make_user('agent', is_staff=True)
        rbac.grant_role(self.agent, rbac.ADMIN_SUPPORT)
        self.owner = make_user('owner', is_staff=True, is_superuser=True)

    def indexed(self, create):
        """Run a write and the indexing it schedules after commit."""
        with self.captureOnCommitCallbacks(execute=True):
            return create()

    def direct_message(self, content='Bonjour, prix secret ?', sender=None):
        return self.indexed(
            lambda: Message.objects.create(
                supplier=self.supplier,
                buyer=self.buyer,
                sender=sender or self.buyer,
                content=content,
            )
        )

    def support_message(self, content='Je ne peux pas me connecter', staff=False):
        thread, _ = SupportConversation.objects.get_or_create(user=self.buyer)
        return self.indexed(
            lambda: SupportMessage.objects.create(
                conversation=thread,
                sender=self.agent if staff else self.buyer,
                content=content,
                is_staff_reply=staff,
            )
        )

    def contact_message(self):
        return self.indexed(
            lambda: ContactMessage.objects.create(
                contact='visiteur@example.com',
                contact_type=ContactMessage.ContactType.EMAIL,
                subject='Un devis',
                message='Je cherche des cartons.',
            )
        )

    def service_request(self):
        account, _ = BuyerAccount.objects.get_or_create(user=self.buyer)
        return self.indexed(
            lambda: ServiceRequest.objects.create(
                account=account,
                requested_by=self.buyer,
                service_type=ServiceRequest.ServiceType.DESIGN,
                title='Étiquette miel',
            )
        )


class IngestTests(Base):
    def test_direct_messages_share_one_conversation_per_pair(self):
        self.direct_message()
        self.direct_message('Voici nos prix', sender=self.supplier_user)

        conversation = Conversation.objects.get()
        self.assertEqual(conversation.thread_key, f'direct:{self.supplier.pk}:{self.buyer.pk}')
        self.assertEqual(
            [entry.direction for entry in conversation.entries.all()], ['inbound', 'outbound']
        )

    def test_support_status_follows_the_source(self):
        message = self.support_message()
        thread = message.conversation
        thread.status = SupportConversation.Status.CLOSED
        self.indexed(thread.save)

        self.assertEqual(Conversation.objects.get().status, Conversation.Status.CLOSED)

    def test_empty_support_thread_is_not_listed(self):
        self.indexed(lambda: SupportConversation.objects.create(user=self.buyer))
        self.assertFalse(Conversation.objects.exists())

    def test_contact_form_status_follows_the_source(self):
        message = self.contact_message()
        self.assertEqual(Conversation.objects.get().status, Conversation.Status.OPEN)

        message.status = ContactMessage.Status.HANDLED
        self.indexed(lambda: message.save(update_fields=['status']))

        self.assertEqual(Conversation.objects.get().status, Conversation.Status.CLOSED)
        self.assertEqual(HubEntry.objects.count(), 1)

    def test_service_request_and_its_messages(self):
        request = self.service_request()
        self.indexed(
            lambda: ServiceRequestMessage.objects.create(
                request=request,
                author=self.agent,
                role=ServiceRequestMessage.Role.TEAM,
                body='Pouvez-vous préciser ?',
            )
        )

        conversation = Conversation.objects.get()
        self.assertEqual(
            [entry.kind for entry in conversation.entries.all()], ['activity', 'message']
        )
        self.assertEqual(conversation.links.get().target, request)

    def test_deleting_the_source_removes_the_index(self):
        message = self.direct_message()
        self.indexed(message.delete)

        self.assertFalse(HubEntry.objects.exists())
        self.assertFalse(Conversation.objects.exists())

    def test_indexing_failure_does_not_break_the_write(self):
        with mock.patch(
            'communication_hub.sources.direct_message.ingest', side_effect=RuntimeError('boom')
        ):
            with self.assertLogs('communication_hub.signals', level='ERROR'):
                self.direct_message()

        self.assertEqual(Message.objects.count(), 1)

    def test_backfill_can_run_twice(self):
        # Created without running the on-commit callbacks, like pre-existing rows.
        Message.objects.create(
            supplier=self.supplier, buyer=self.buyer, sender=self.buyer, content='Ancien'
        )
        SupportMessage.objects.create(
            conversation=SupportConversation.objects.create(user=self.buyer),
            sender=self.buyer,
            content='Aide',
        )
        self.assertFalse(Conversation.objects.exists())

        call_command('hub_backfill', verbosity=0, stdout=mock.Mock())
        first = (Conversation.objects.count(), HubEntry.objects.count())
        call_command('hub_backfill', verbosity=0, stdout=mock.Mock())

        self.assertEqual(first, (2, 2))
        self.assertEqual((Conversation.objects.count(), HubEntry.objects.count()), first)


class AccessTests(Base):
    def test_only_staff_with_the_permission_get_in(self):
        no_role = make_user('stagiaire', is_staff=True)
        for url in (f'{BASE}/summary/', f'{BASE}/conversations/'):
            self.assertEqual(client_for().get(url).status_code, 401)
            self.assertEqual(client_for(self.buyer).get(url).status_code, 403)
            self.assertEqual(client_for(self.supplier_user).get(url).status_code, 403)
            self.assertEqual(client_for(no_role).get(url).status_code, 403)
            self.assertEqual(client_for(self.agent).get(url).status_code, 200)

    def test_role_without_staff_flag_is_refused(self):
        rbac.grant_role(self.buyer, rbac.ADMIN_SUPPORT)
        response = client_for(self.buyer).get(f'{BASE}/conversations/')
        self.assertEqual(response.status_code, 403)

    def test_private_text_is_hidden_without_the_private_permission(self):
        self.direct_message()
        pk = Conversation.objects.get().pk
        client = client_for(self.agent)

        listed = client.get(f'{BASE}/conversations/').json()['results'][0]
        entry = client.get(f'{BASE}/conversations/{pk}/entries/').json()['results'][0]

        self.assertTrue(listed['isPrivate'])
        self.assertIsNone(listed['preview'])
        self.assertIsNone(entry['body'])
        self.assertTrue(entry['restricted'])
        self.assertFalse(AuditLog.objects.filter(action='communications.private_read').exists())

    def test_private_read_is_allowed_and_audited(self):
        self.direct_message()
        pk = Conversation.objects.get().pk

        response = client_for(self.owner).get(f'{BASE}/conversations/{pk}/entries/')

        self.assertEqual(response.json()['results'][0]['body'], 'Bonjour, prix secret ?')
        audit = AuditLog.objects.get(action='communications.private_read')
        self.assertEqual((audit.actor, audit.entity_id), (self.owner, pk))

    def test_search_never_matches_private_text(self):
        self.direct_message()
        self.support_message('Mot secret du support')

        results = client_for(self.owner).get(f'{BASE}/conversations/?q=secret').json()['results']

        self.assertEqual([row['source'] for row in results], ['support'])


class InboxTests(Base):
    def test_list_filters_and_summary(self):
        self.support_message()
        self.contact_message()
        client = client_for(self.agent)

        rows = client.get(f'{BASE}/conversations/?source=contact_form').json()['results']
        summary = client.get(f'{BASE}/summary/').json()

        self.assertEqual([row['subject'] for row in rows], ['Un devis'])
        self.assertEqual(rows[0]['preview'], 'Je cherche des cartons.')
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['unread'], 2)
        self.assertEqual(summary['bySource'], {'contact_form': 1, 'support': 1})

    def test_invalid_filter_is_rejected(self):
        response = client_for(self.agent).get(f'{BASE}/conversations/?status=nope')
        self.assertEqual(response.status_code, 400)

    def test_read_state_is_per_staff_member_and_returns_on_new_message(self):
        message = self.support_message()
        pk = Conversation.objects.get().pk
        client = client_for(self.agent)

        def unread(who):
            return client_for(who).get(f'{BASE}/conversations/{pk}/').json()['unread']

        self.assertEqual(client.post(f'{BASE}/conversations/{pk}/read/').status_code, 204)
        self.assertFalse(unread(self.agent))
        self.assertTrue(unread(self.owner))
        message.refresh_from_db()
        self.assertIsNone(message.read_at)

        self.support_message('Toujours bloqué')
        self.assertTrue(unread(self.agent))

    def test_timeline_returns_full_text_and_links(self):
        request = self.service_request()
        pk = Conversation.objects.get().pk
        client = client_for(self.agent)

        detail = client.get(f'{BASE}/conversations/{pk}/').json()
        entries = client.get(f'{BASE}/conversations/{pk}/entries/').json()['results']

        self.assertEqual(detail['links'][0]['id'], request.pk)
        self.assertEqual(entries[0]['body'], 'Étiquette miel')


class WorkflowTests(Base):
    def conversation(self):
        return Conversation.objects.get()

    def url(self, suffix=''):
        return f'{BASE}/conversations/{self.conversation().pk}/{suffix}'

    def test_support_request_handled_end_to_end(self):
        thread = self.support_message().conversation
        client = client_for(self.agent)

        assigned = client.patch(self.url(), {'assignedTo': self.agent.pk}, format='json')
        note = client.post(self.url('notes/'), {'body': 'Compte bloqué'}, format='json')
        reply = client.post(self.url('replies/'), {'body': 'C’est réglé'}, format='json')
        closed = client.patch(self.url(), {'status': 'closed'}, format='json')

        self.assertEqual(
            [r.status_code for r in (assigned, note, reply, closed)], [200, 201, 201, 200]
        )
        thread.refresh_from_db()
        self.assertEqual(thread.status, SupportConversation.Status.CLOSED)
        sent = thread.messages.get(is_staff_reply=True)
        self.assertEqual((sent.content, sent.sender), ('C’est réglé', self.agent))
        entries = client.get(self.url('entries/')).json()['results']
        self.assertEqual([e['kind'] for e in entries], ['message', 'note', 'message'])
        self.assertEqual(self.conversation().status, Conversation.Status.CLOSED)
        self.assertEqual(self.conversation().assigned_to, self.agent)

    def test_note_stays_out_of_the_inbox_preview_and_the_participant_tables(self):
        self.support_message()
        before = self.conversation().last_message_at
        client = client_for(self.agent)

        client.post(self.url('notes/'), {'body': 'Interne'}, format='json')

        self.assertEqual(SupportMessage.objects.count(), 1)
        self.assertEqual(self.conversation().last_message_at, before)
        row = client.get(f'{BASE}/conversations/').json()['results'][0]
        self.assertEqual(row['preview'], 'Je ne peux pas me connecter')

    def test_reply_to_a_service_request_goes_to_the_buyer_thread(self):
        request = self.service_request()

        response = client_for(self.agent).post(
            self.url('replies/'), {'body': 'Reçu'}, format='json'
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(request.messages.get().role, ServiceRequestMessage.Role.TEAM)

    def test_no_reply_into_a_private_conversation(self):
        self.direct_message()

        response = client_for(self.owner).post(
            self.url('replies/'), {'body': 'Intrusion'}, format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Message.objects.count(), 1)

    def test_notes_stay_readable_on_a_private_conversation(self):
        self.direct_message()
        client = client_for(self.agent)
        client.post(self.url('notes/'), {'body': 'À surveiller'}, format='json')

        entries = client.get(self.url('entries/')).json()['results']

        self.assertEqual([e['body'] for e in entries], ['À surveiller', None])

    def test_actions_need_their_own_permission(self):
        self.support_message()
        reader = make_user('lecteur', is_staff=True)
        PlatformRole.objects.create(
            code='HUB_READER', label='Lecteur', permissions=[rbac.COMMUNICATIONS_READ]
        )
        rbac.grant_role(reader, 'HUB_READER')
        client = client_for(reader)

        self.assertEqual(client.get(self.url()).status_code, 200)
        self.assertFalse(client.get(self.url()).json()['canReply'])
        for response in (
            client.patch(self.url(), {'status': 'closed'}, format='json'),
            client.post(self.url('notes/'), {'body': 'x'}, format='json'),
            client.post(self.url('replies/'), {'body': 'x'}, format='json'),
        ):
            self.assertEqual(response.status_code, 403)
        self.assertEqual(SupportMessage.objects.count(), 1)

    def test_only_staff_with_hub_access_can_be_assigned(self):
        self.support_message()

        response = client_for(self.agent).patch(
            self.url(), {'assignedTo': self.buyer.pk}, format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.conversation().assigned_to)

    def test_closed_private_conversation_reopens_on_a_new_message(self):
        self.direct_message()
        client_for(self.agent).patch(self.url(), {'status': 'closed'}, format='json')
        self.assertEqual(self.conversation().status, Conversation.Status.CLOSED)

        self.direct_message('Toujours là ?')

        self.assertEqual(self.conversation().status, Conversation.Status.OPEN)

    def test_empty_reply_is_rejected(self):
        self.support_message()
        response = client_for(self.agent).post(
            self.url('replies/'), {'body': '   '}, format='json'
        )
        self.assertEqual(response.status_code, 400)


class CommerceSourceTests(Base):
    def product(self):
        category = Category.objects.create(name_en='Box', slug='hub-box')
        return Product.objects.create(supplier=self.supplier, category=category, name='Caisse')

    def test_order_and_its_status_changes(self):
        product = self.product()
        order = self.indexed(
            lambda: Order.objects.create(
                buyer=self.buyer,
                supplier=self.supplier,
                product=product,
                quantity=10,
                unit_price=5,
            )
        )
        order.status = Order.Status.CANCELLED
        self.indexed(order.save)
        self.indexed(
            lambda: OrderStatusEvent.objects.create(
                order=order, from_status='pending', to_status='cancelled', actor=self.buyer
            )
        )

        conversation = Conversation.objects.get(source_type=Conversation.Source.ORDER)
        self.assertEqual(conversation.status, Conversation.Status.CLOSED)
        self.assertEqual(conversation.entries.count(), 2)
        self.assertEqual(conversation.allowed_statuses, [])

    def test_workflow_status_cannot_be_changed_from_the_hub(self):
        self.service_request()
        conversation = Conversation.objects.get()

        response = client_for(self.agent).patch(
            f'{BASE}/conversations/{conversation.pk}/', {'status': 'closed'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_rfq_summary_does_not_copy_the_free_text(self):
        self.indexed(
            lambda: RFQRequest.objects.create(
                buyer=self.buyer,
                supplier=self.supplier,
                name='Acheteur',
                message='Mon budget confidentiel',
            )
        )

        entry = HubEntry.objects.get()
        self.assertIn('Demande de devis envoyée', entry.preview)
        self.assertNotIn('confidentiel', entry.preview)

    def test_follow_and_unfollow(self):
        follow = self.indexed(
            lambda: BuyerFavoriteSupplier.objects.create(
                buyer=self.buyer, supplier=self.supplier
            )
        )
        self.assertEqual(Conversation.objects.get().source_type, 'follow')

        self.indexed(follow.delete)

        self.assertFalse(Conversation.objects.exists())

    def test_pakmedia_question_is_listed_and_private_thread_is_private(self):
        question = self.indexed(
            lambda: Post.objects.create(
                type=Post.Type.QUESTION, author=self.buyer, title='Quelle boîte ?', slug='q-1'
            )
        )
        self.indexed(
            lambda: Comment.objects.create(
                post=question, author=self.supplier_user, body='Une caisse'
            )
        )
        thread = PrivateThread.objects.create(
            post=question, buyer=self.buyer, supplier=self.supplier
        )
        self.indexed(
            lambda: PrivateMessage.objects.create(
                thread=thread, sender=self.supplier_user, body='En privé'
            )
        )

        public = Conversation.objects.get(source_type='pakmedia_question')
        private = Conversation.objects.get(source_type='pakmedia_thread')
        self.assertFalse(public.is_private)
        self.assertEqual(public.entries.count(), 2)
        self.assertTrue(private.is_private)

    def test_backfill_covers_the_new_sources(self):
        BuyerFavoriteSupplier.objects.create(buyer=self.buyer, supplier=self.supplier)
        RFQRequest.objects.create(buyer=self.buyer, supplier=self.supplier, name='A')

        call_command('hub_backfill', stdout=mock.Mock())
        call_command('hub_backfill', stdout=mock.Mock())

        self.assertEqual(
            sorted(Conversation.objects.values_list('source_type', flat=True)), ['follow', 'rfq']
        )
        self.assertEqual(HubEntry.objects.count(), 2)
