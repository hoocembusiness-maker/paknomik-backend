"""Public availability, supplier-owned heartbeat, and product mode API coverage."""

from datetime import date, datetime, time, timedelta, timezone
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from user.api.serializers import (
    ProductListSerializer,
    SupplierDetailSerializer,
    SupplierListSerializer,
    SupplierProductSerializer,
)
from user.availability import (
    get_availability_for_suppliers,
    get_supplier_availability,
    record_supplier_heartbeat,
)
from user.models import (
    Category,
    LeavePeriod,
    Product,
    Supplier,
    SupplierAvailabilitySettings,
    User,
    WorkingHours,
)


NOW = datetime(2026, 11, 22, 8, tzinfo=timezone.utc)


class AvailabilityClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@override_settings(CACHES={
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'availability-api-tests',
    },
})
class AvailabilityApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.supplier = Supplier.objects.create(
            company_name='Availability supplier',
            email='availability-supplier@example.com',
            is_active=True,
            is_featured=False,
            is_ghost=False,
        )
        cls.other_supplier = Supplier.objects.create(
            company_name='Other availability supplier',
            email='other-availability-supplier@example.com',
            is_active=True,
            is_featured=False,
            is_ghost=False,
        )
        for supplier in (cls.supplier, cls.other_supplier):
            SupplierAvailabilitySettings.objects.create(
                supplier=supplier,
                timezone='Africa/Algiers',
                uses_default_hours=False,
            )
        cls.supplier_user = User.objects.create_user(
            username='availability_supplier',
            email='availability-user@example.com',
            supplier=cls.supplier,
        )
        cls.buyer = User.objects.create_user(
            username='availability_buyer',
            email='availability-buyer@example.com',
        )
        cls.category = Category.objects.create(
            name_en='Availability packaging',
            name_fr='Emballage disponibilite',
        )

    def setUp(self):
        self.client = APIClient()
        self.heartbeat_url = reverse('api_supplier_availability_heartbeat')
        self.list_url = reverse('api_suppliers')
        self.detail_url = reverse('api_supplier_detail', args=[self.supplier.pk])
        cache.clear()
        self.addCleanup(cache.clear)
        clock = patch('user.availability.datetime', AvailabilityClock)
        clock.start()
        self.addCleanup(clock.stop)

    def public_availabilities(self):
        listing = self.client.get(self.list_url)
        detail = self.client.get(self.detail_url, {'track': '0'})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        suppliers = {row['id']: row for row in listing.json()}
        payloads = (
            suppliers[self.supplier.pk]['availability'],
            detail.json()['availability'],
        )
        for payload in payloads:
            self.assertEqual(set(payload), {
                'status', 'label_key', 'next_change_at', 'return_date', 'timezone',
            })
            self.assertEqual(payload['timezone'], 'Africa/Algiers')
        return payloads

    def test_public_list_and_detail_become_online_after_heartbeat(self):
        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'ferme')
            self.assertEqual(payload['label_key'], 'availability.closed')

        self.client.force_authenticate(self.supplier_user)
        response = self.client.post(self.heartbeat_url, {}, format='json')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b'')
        self.client.force_authenticate(user=None)

        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'en_ligne')
            self.assertEqual(payload['label_key'], 'availability.online')

    def test_open_hours_and_next_change_serialize_as_json(self):
        WorkingHours.objects.create(
            supplier=self.supplier, weekday=7, start=time(8), end=time(16),
        )
        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'ouvert')
            self.assertEqual(payload['label_key'], 'availability.open')
            self.assertEqual(payload['next_change_at'], '2026-11-22T15:00:00Z')
            self.assertIsNone(payload['return_date'])

    def test_leave_takes_priority_and_dates_serialize_as_json(self):
        LeavePeriod.objects.create(
            supplier=self.supplier,
            start_date=date(2026, 11, 22),
            end_date=date(2026, 11, 23),
            return_message='Private scheduling note',
        )
        record_supplier_heartbeat(self.supplier.pk)
        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'en_conge')
            self.assertEqual(payload['label_key'], 'availability.on_leave')
            self.assertEqual(payload['return_date'], '2026-11-24')
            self.assertEqual(payload['next_change_at'], '2026-11-23T23:00:00Z')

    def test_show_online_false_hides_presence_in_public_responses(self):
        SupplierAvailabilitySettings.objects.filter(supplier=self.supplier).update(
            show_online=False,
        )
        self.client.force_authenticate(self.supplier_user)
        response = self.client.post(self.heartbeat_url, {}, format='json')
        self.assertEqual(response.status_code, 204)
        self.client.force_authenticate(user=None)
        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'ferme')
            self.assertEqual(payload['label_key'], 'availability.closed')

    def test_expired_heartbeat_uses_schedule_status(self):
        record_supplier_heartbeat(self.supplier.pk, seen_at=NOW - timedelta(minutes=5))
        for payload in self.public_availabilities():
            self.assertEqual(payload['status'], 'ferme')

    def test_anonymous_heartbeat_is_rejected(self):
        with patch('user.api.availability_views.record_supplier_heartbeat') as record:
            response = self.client.post(
                self.heartbeat_url, {'supplier_id': self.supplier.pk}, format='json',
            )
        self.assertEqual(response.status_code, 401)
        record.assert_not_called()

    def test_buyer_heartbeat_is_forbidden(self):
        self.client.force_authenticate(self.buyer)
        with patch('user.api.availability_views.record_supplier_heartbeat') as record:
            response = self.client.post(
                self.heartbeat_url, {'supplier_id': self.supplier.pk}, format='json',
            )
        self.assertEqual(response.status_code, 403)
        record.assert_not_called()

    def test_heartbeat_ignores_other_supplier_ids_in_body_and_query(self):
        self.client.force_authenticate(self.supplier_user)
        with patch(
            'user.api.availability_views.record_supplier_heartbeat',
            wraps=record_supplier_heartbeat,
        ) as record:
            response = self.client.post(
                f'{self.heartbeat_url}?supplier_id={self.other_supplier.pk}',
                {
                    'id': self.other_supplier.pk,
                    'supplier': self.other_supplier.pk,
                    'supplier_id': self.other_supplier.pk,
                },
                format='json',
            )
        self.assertEqual(response.status_code, 204)
        record.assert_called_once_with(self.supplier.pk)
        self.client.force_authenticate(user=None)
        listing = self.client.get(self.list_url)
        self.assertEqual(listing.status_code, 200)
        suppliers = {row['id']: row['availability'] for row in listing.json()}
        self.assertEqual(suppliers[self.supplier.pk]['status'], 'en_ligne')
        self.assertEqual(suppliers[self.other_supplier.pk]['status'], 'ferme')

    def test_heartbeat_does_not_accept_get(self):
        self.client.force_authenticate(self.supplier_user)
        with patch('user.api.availability_views.record_supplier_heartbeat') as record:
            response = self.client.get(self.heartbeat_url)
        self.assertEqual(response.status_code, 405)
        record.assert_not_called()

    def test_list_uses_one_batch_and_no_per_supplier_availability_calls(self):
        with patch(
            'user.api.serializers.get_availability_for_suppliers',
            wraps=get_availability_for_suppliers,
        ) as batch, patch('user.api.serializers.get_supplier_availability') as single:
            response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        batch.assert_called_once()
        single.assert_not_called()
        supplier_ids = {supplier.pk for supplier in batch.call_args.args[0]}
        self.assertEqual(supplier_ids, {row['id'] for row in response.json()})
        self.assertTrue({self.supplier.pk, self.other_supplier.pk} <= supplier_ids)

    def test_single_serialization_fetches_availability_only_when_not_attached(self):
        with patch(
            'user.api.serializers.get_supplier_availability',
            wraps=get_supplier_availability,
        ) as single:
            first = SupplierListSerializer(self.supplier).data['availability']
            second = SupplierListSerializer(self.supplier).data['availability']
        single.assert_called_once_with(self.supplier)
        self.assertEqual(first, second)
        self.assertEqual(first['status'], 'ferme')

    def test_attached_availability_only_exposes_public_fields(self):
        get_supplier_availability(self.supplier)
        self.supplier.availability = {
            **self.supplier.availability,
            'last_seen': NOW,
            'last_seen_utc': NOW,
            'show_online': True,
        }
        payload = SupplierListSerializer(self.supplier).data['availability']
        self.assertEqual(set(payload), {
            'status', 'label_key', 'next_change_at', 'return_date', 'timezone',
        })

    def test_product_modes_are_explicit_in_public_list_and_supplier_detail(self):
        expected = {}
        for name, offer_mode, is_mixed, listing_type in (
            ('Stock', Product.OfferMode.STOCK, True, Product.ListingType.MAKE),
            ('Custom', Product.OfferMode.SUR_MESURE, False, Product.ListingType.SELL),
            ('Legacy', '', False, Product.ListingType.SELL),
        ):
            product = Product.objects.create(
                supplier=self.supplier,
                category=self.category,
                name=name,
                description='Packaging product',
                offer_mode=offer_mode,
                is_mixed=is_mixed,
                listing_type=listing_type,
            )
            expected[product.pk] = (offer_mode, is_mixed, listing_type)

        listing = self.client.get(reverse('api_products'), {'supplier_id': self.supplier.pk})
        detail = self.client.get(self.detail_url, {'track': '0'})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        for products in (listing.json(), detail.json()['products']):
            self.assertEqual({row['id'] for row in products}, set(expected))
            for row in products:
                self.assertEqual(
                    (row['offerMode'], row['isMixed'], row['listingType']),
                    expected[row['id']],
                )

    def test_status_refresh_is_public_and_does_not_log_profile_visits(self):
        from user.models import Event

        url = reverse('api_supplier_availability', args=[self.supplier.pk])
        before = Event.objects.count()
        record_supplier_heartbeat(self.supplier.pk)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'en_ligne')
        self.assertEqual(Event.objects.count(), before)
        self.assertEqual(set(response.json()), {
            'status', 'label_key', 'next_change_at', 'return_date', 'timezone',
        })

    def test_status_refresh_hides_inactive_and_ghost_suppliers(self):
        url = reverse('api_supplier_availability', args=[self.supplier.pk])
        for fields in ({'is_active': False}, {'is_active': True, 'is_ghost': True}):
            Supplier.objects.filter(pk=self.supplier.pk).update(**fields)
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_new_serializer_fields_are_read_only(self):
        for serializer_class in (SupplierListSerializer, SupplierDetailSerializer):
            self.assertTrue(serializer_class().fields['availability'].read_only)
        for serializer_class in (SupplierProductSerializer, ProductListSerializer):
            fields = serializer_class().fields
            self.assertTrue(fields['offerMode'].read_only)
            self.assertTrue(fields['isMixed'].read_only)
