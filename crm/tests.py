import re

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from crm.access import member_for, visible
from crm.models import SupplierInvitation, SupplierMember
from user.models import CrmCompany, Supplier, User


def account(name, **extra):
    return User.objects.create_user(
        username=name, email=f'{name}@example.com', password='x', **extra
    )


def client_for(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user)
    return client


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    FRONTEND_URL='https://paknomik.test',
)
class TeamTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(company_name='Boîtes Co', email='b@s.test')
        self.other = Supplier.objects.create(company_name='Sacs Co', email='s@s.test')
        self.manager = account('chef', supplier=self.supplier)
        self.other_manager = account('rival', supplier=self.other)
        self.sales = account('vendeur')

    def invite(self, email='vendeur@example.com', manager=None):
        return client_for(manager or self.manager).post(
            reverse('crm_invitations'), {'email': email}, format='json'
        )

    def token(self):
        return re.search(r'#token=(\S+)', mail.outbox[-1].body).group(1)

    def accept(self, user, token):
        return client_for(user).post(
            reverse('crm_invitation_accept'), {'token': token}, format='json'
        )

    def join(self):
        self.invite()
        self.assertEqual(self.accept(self.sales, self.token()).status_code, 200)
        return SupplierMember.objects.get(user=self.sales)

    def test_a_supplier_account_is_a_manager(self):
        response = client_for(self.manager).get(reverse('crm_me'))
        self.assertEqual(response.data['membership']['role'], 'manager')
        self.assertIsNone(client_for(self.sales).get(reverse('crm_me')).data['membership'])

    def test_a_representative_opens_nothing_outside_the_crm(self):
        self.join()
        self.sales.refresh_from_db()
        self.assertIsNone(self.sales.supplier_id)
        for name in ('api_crm_contacts', 'api_crm_companies', 'api_supplier_contacts'):
            self.assertEqual(client_for(self.sales).get(reverse(name)).status_code, 403, name)
        self.assertEqual(client_for(self.sales).get(reverse('crm_team')).status_code, 403)

    def test_an_invitation_works_once_and_only_for_its_address(self):
        self.assertEqual(self.invite().status_code, 201)
        token = self.token()
        self.assertNotIn(token, SupplierInvitation.objects.get().token_hash)
        lookup = client_for().post(
            reverse('crm_invitation_lookup'), {'token': token}, format='json'
        )
        self.assertEqual(lookup.data['supplierName'], 'Boîtes Co')
        self.assertEqual(self.accept(account('intrus'), token).status_code, 400)
        self.assertEqual(self.accept(self.sales, token).status_code, 200)
        self.assertEqual(self.accept(self.sales, token).status_code, 400)

    def test_an_expired_or_replaced_invitation_is_refused(self):
        self.invite()
        first = self.token()
        self.invite()
        self.assertEqual(self.accept(self.sales, first).status_code, 400)
        SupplierInvitation.objects.update(expires_at=timezone.now())
        self.assertEqual(self.accept(self.sales, self.token()).status_code, 400)

    def test_a_representative_of_one_team_cannot_join_another(self):
        self.join()
        self.invite(manager=self.other_manager)
        self.assertEqual(self.accept(self.sales, self.token()).status_code, 400)

    def test_only_its_manager_can_disable_a_representative(self):
        member = self.join()
        url = reverse('crm_member', args=[member.pk])
        refused = client_for(self.other_manager).patch(url, {'status': 'disabled'}, format='json')
        self.assertEqual(refused.status_code, 404)
        done = client_for(self.manager).patch(url, {'status': 'disabled'}, format='json')
        self.assertEqual(done.status_code, 200)
        self.assertIsNone(member_for(self.sales))

    def test_a_manager_row_cannot_be_disabled_here(self):
        own = member_for(self.manager)
        response = client_for(self.manager).patch(
            reverse('crm_member', args=[own.pk]), {'status': 'disabled'}, format='json'
        )
        self.assertEqual(response.status_code, 400)

    def test_an_unlinked_manager_loses_access(self):
        self.assertIsNotNone(member_for(self.manager))
        self.manager.supplier = None
        self.manager.save()
        self.assertIsNone(member_for(self.manager))

    def test_who_sees_which_record(self):
        member = self.join()
        mine = CrmCompany.objects.create(
            supplier=self.supplier, name='A', owner_user=self.sales
        )
        CrmCompany.objects.create(supplier=self.supplier, name='B')
        CrmCompany.objects.create(supplier=self.other, name='C', owner_user=self.sales)

        def names(who):
            return sorted(c.name for c in visible(CrmCompany.objects.all(), who))

        self.assertEqual(names(member), [mine.name])
        self.assertEqual(names(member_for(self.manager)), ['A', 'B'])
        self.assertEqual(names(None), [])
