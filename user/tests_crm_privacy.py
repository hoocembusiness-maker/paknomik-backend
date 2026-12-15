"""What a supplier may learn about a buyer, and who may sign in as someone else."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from user import crm, rbac
from user.models import AuditLog, Category, CrmContact, RFQRequest, User
from user.tests_crm_pragmadinar import make_buyer, make_supplier, make_supplier_user


class MaskedContactTests(TestCase):
    def setUp(self):
        self.supplier = make_supplier('Privacy Pack')
        self.buyer = make_buyer('private')
        self.client = APIClient()
        self.client.force_authenticate(make_supplier_user(self.supplier))
        self.contact = crm.sync_from_favorite(self.supplier, self.buyer)

    def found(self, name, term):
        response = self.client.get(reverse(name), {'search': term})
        self.assertEqual(response.status_code, 200)
        data = response.data
        return data['results'] if isinstance(data, dict) else data

    def test_a_masked_address_cannot_be_found_by_searching(self):
        for name in ('api_crm_contacts', 'api_crm_companies'):
            self.assertEqual(len(self.found(name, self.buyer.email)), 0, name)
        CrmContact.objects.filter(pk=self.contact.pk).update(contact_consent=True)
        for name in ('api_crm_contacts', 'api_crm_companies'):
            self.assertEqual(len(self.found(name, self.buyer.email)), 1, name)

    def test_deleting_the_buyer_account_does_not_reveal_coordinates(self):
        self.buyer.delete()
        contact = CrmContact.objects.get(pk=self.contact.pk)
        self.assertEqual((contact.email, contact.phone, contact.whatsapp), ('', '', ''))

    def test_a_shared_contact_keeps_its_coordinates(self):
        CrmContact.objects.filter(pk=self.contact.pk).update(contact_consent=True)
        self.buyer.delete()
        self.assertTrue(CrmContact.objects.get(pk=self.contact.pk).email)


class SearchIntentTests(TestCase):
    def shown_after_a_search(self, **subscription):
        supplier = make_supplier('Search Pack')
        for field, value in subscription.items():
            setattr(supplier, field, value)
        supplier.save()
        category = Category.objects.create(name_en='Boxes', level=1)
        subcategory = Category.objects.create(name_en='Carton', parent=category, level=2)
        contact = crm.sync_from_category_intent(supplier, make_buyer('s'), subcategory)
        return crm.contact_payload(contact)['email']

    def test_a_premium_supplier_sees_who_searched(self):
        self.assertTrue(self.shown_after_a_search(subscription_type='Gold'))

    def test_an_expired_premium_subscription_does_not(self):
        ended = timezone.now() - timedelta(days=1)
        self.assertEqual(
            self.shown_after_a_search(subscription_type='Extra', subscription_end_date=ended), ''
        )


class PremiumSeesVisitorsTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user(
            username='visitor', email='visitor@example.com', password='x',
            phone_number='0550000000',
        )

    def _visit(self, **subscription):
        supplier = make_supplier(f"Boutique {subscription['subscription_type']}")
        for field, value in subscription.items():
            setattr(supplier, field, value)
        supplier.save()
        return crm.sync_from_boutique_visit(supplier, self.buyer)

    def test_a_premium_supplier_sees_a_visitor_directly(self):
        payload = crm.contact_payload(self._visit(subscription_type='Gold'))
        self.assertEqual(payload['email'], 'visitor@example.com')
        self.assertEqual(payload['phone'], '0550000000')
        self.assertFalse(payload['masked'])

    def test_other_suppliers_still_see_a_masked_visitor(self):
        classic = self._visit(subscription_type='Classic')
        expired = self._visit(
            subscription_type='Extra',
            subscription_end_date=timezone.now() - timedelta(days=1),
        )
        for contact in (classic, expired):
            self.assertTrue(crm.contact_payload(contact)['masked'])

    def test_premium_visibility_ends_with_the_subscription(self):
        contact = self._visit(subscription_type='Extra')
        self.assertFalse(crm.contact_payload(contact)['masked'])
        supplier = contact.supplier
        supplier.subscription_end_date = timezone.now() - timedelta(days=1)
        supplier.save()
        contact.refresh_from_db()
        self.assertTrue(crm.contact_payload(contact)['masked'])


class GuestDuplicateTests(TestCase):
    def setUp(self):
        self.supplier = make_supplier('Guest Pack')

    def request(self, email='guest@example.com'):
        return RFQRequest.objects.create(
            supplier=self.supplier, name='Ali Ben', email=email, phone='0550000000', message='x'
        )

    def test_replaying_a_guest_request_adds_nothing(self):
        rfq = self.request()
        for _ in range(3):
            crm.sync_from_rfq(rfq)
        crm.mark_proposal_sent(self.supplier, rfq=rfq)
        self.assertEqual(crm.contacts_for(self.supplier).count(), 1)
        self.assertEqual(crm.opportunities_for(self.supplier).count(), 1)

    def test_a_different_address_stays_a_different_contact(self):
        crm.sync_from_rfq(self.request())
        crm.sync_from_rfq(self.request(email='other@example.com'))
        self.assertEqual(crm.contacts_for(self.supplier).count(), 2)


class ImpersonationTests(TestCase):
    def setUp(self):
        rbac.seed_roles()
        self.target = make_buyer('target')
        self.staff = User.objects.create_user(
            username='staff', email='staff@example.com', password='x', is_staff=True
        )

    def impersonate(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client.post(reverse('api_admin_impersonate', args=[self.target.pk]))

    def test_a_staff_account_without_the_permission_is_refused(self):
        rbac.grant_role(self.staff, rbac.ADMIN_GENERAL)
        self.assertEqual(self.impersonate(self.staff).status_code, 403)

    def test_an_ultra_administrator_may_and_it_is_recorded(self):
        owner = User.objects.create_superuser(
            username='owner', email='owner@example.com', password='x'
        )
        self.assertEqual(self.impersonate(owner).status_code, 200)
        self.assertTrue(
            AuditLog.objects.filter(action='users.impersonate', entity_id=self.target.pk).exists()
        )
