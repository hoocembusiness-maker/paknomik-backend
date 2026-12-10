import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from pakmedia import services
from pakmedia.models import Banner, Post, PostImage
from user.models import AppNotification, Category, Product, ProductImage, Supplier

User = get_user_model()


def make_user(name, *, supplier=None, verified=True):
    return User.objects.create_user(
        username=name,
        email=f'{name}@example.com',
        password='x',
        first_name=name,
        supplier=supplier,
        email_verified=verified,
    )


def client_for(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user)
    return client


def png(name='a.png'):
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4)).save(buffer, 'PNG')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/png')


@override_settings(
    STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    }
)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.classic = Supplier.objects.create(company_name='Classic Co', email='c@s.test')
        self.premium = Supplier.objects.create(
            company_name='Premium Co', email='p@s.test', subscription_type='Gold'
        )
        self.classic_user = make_user('classic', supplier=self.classic)
        self.premium_user = make_user('premium', supplier=self.premium)
        self.buyer = make_user('buyer')
        self.category = Category.objects.create(name_en='Box', slug='pm-box')

    def question(self, title='Quelle boîte ?'):
        return services.create_question(self.buyer, title=title, body='Besoin de conseil')

    def community(self, user):
        return client_for(user).post(
            '/api/pakmedia/posts/',
            {'title': 'News', 'body': 'Texte', 'communityKind': 'announcement'},
        )


class ProductSyncTests(Base):
    def product(self):
        return Product.objects.create(
            supplier=self.classic, category=self.category, name='Pot', description='Un pot'
        )

    def test_product_creates_and_updates_post(self):
        product = self.product()
        product.name = 'Pot neuf'
        product.save()
        post = Post.objects.get(product=product)
        self.assertEqual((post.type, post.title, post.status), ('product', 'Pot neuf', 'published'))
        self.assertEqual(Post.objects.count(), 1)
        self.assertEqual(services.quota_for(self.classic)['used'], 0)
        data = client_for().get(f'/api/pakmedia/posts/{post.slug}/').json()
        self.assertEqual(data['productUrl'], f'/product/{product.pk}/')

    def test_images_are_copied_with_a_maximum_of_four(self):
        product = self.product()
        for index in range(5):
            ProductImage.objects.create(product=product, image=f'products/{index}.png')
        self.assertEqual(product.pakmedia_post.images.count(), 4)
        product.delete()
        self.assertFalse(Post.objects.exists())

    def test_disabled_product_hides_post_and_admin_hide_sticks(self):
        product = self.product()
        product.is_active = False
        product.save()
        self.assertEqual(Post.objects.get().status, 'hidden')
        product.is_active = True
        product.save()
        services.hide(Post.objects.get())
        product.save()
        self.assertEqual(Post.objects.get().status, 'hidden')


class PublishingTests(Base):
    def test_create_community_post_with_images(self):
        response = client_for(self.classic_user).post(
            '/api/pakmedia/posts/',
            {'title': 'Été', 'body': 'b', 'communityKind': 'availability', 'images': [png()]},
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['type'], 'community')
        self.assertEqual(response.data['slug'], f"ete-{response.data['id']}")
        self.assertEqual(len(response.data['images']), 1)

    def test_more_than_four_images_rejected(self):
        response = client_for(self.buyer).post(
            '/api/pakmedia/posts/',
            {'title': 't', 'body': 'b', 'images': [png(f'{i}.png') for i in range(5)]},
            format='multipart',
        )
        self.assertEqual(response.status_code, 400)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PostImage.objects.create(post=self.question(), image='x.png', position=5)

    def test_buyer_post_is_a_published_question(self):
        response = client_for(self.buyer).post('/api/pakmedia/posts/', {'title': 'q', 'body': 'b'})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data['type'], response.data['status']), ('question', 'published'))

    def test_unverified_email_cannot_publish_comment_or_contact(self):
        post = self.question()
        buyer = make_user('nv', verified=False)
        self.premium_user.email_verified = False
        self.premium_user.save()
        calls = [
            client_for(buyer).post('/api/pakmedia/posts/', {'title': 'q', 'body': 'b'}),
            client_for(self.premium_user).post(
                f'/api/pakmedia/posts/{post.pk}/comments/', {'body': 'x'}
            ),
            client_for(self.premium_user).post(
                f'/api/pakmedia/posts/{post.pk}/private/', {'body': 'x'}
            ),
        ]
        self.assertEqual([r.status_code for r in calls], [403, 403, 403])

    def test_question_limit_is_five_per_day(self):
        client = client_for(self.buyer)
        codes = [
            client.post('/api/pakmedia/posts/', {'title': 'q', 'body': 'b'}).status_code
            for _ in range(6)
        ]
        self.assertEqual(codes, [201] * 5 + [429])

    def test_monthly_quota_classic_and_premium(self):
        for user, limit in ((self.classic_user, 2), (self.premium_user, 10)):
            codes = [self.community(user).status_code for _ in range(limit + 1)]
            self.assertEqual(codes, [201] * limit + [403])
        self.assertIn('Quota atteint', self.community(self.classic_user).data['error'])
        Post.objects.filter(supplier=self.classic).update(
            created_at=timezone.now() - timedelta(days=40)
        )
        self.assertEqual(self.community(self.classic_user).status_code, 201)

    def test_quota_endpoint(self):
        self.community(self.classic_user)
        data = client_for(self.classic_user).get('/api/pakmedia/quota/').json()
        self.assertEqual(data, {'plan': 'Classic', 'used': 1, 'limit': 2, 'remaining': 1})
        self.assertEqual(client_for(self.buyer).get('/api/pakmedia/quota/').status_code, 403)

    def test_expired_subscription_is_classic(self):
        self.premium.subscription_end_date = timezone.now() - timedelta(days=1)
        self.assertEqual(services.plan_for(self.premium), 'Classic')


class FeedAndDetailTests(Base):
    @override_settings(PAKMEDIA_BANNER_EVERY=2)
    def test_feed_cursor_filters_and_banners(self):
        for index in range(22):
            self.question(f'q{index}')
        pending = self.question('secret')
        Post.objects.filter(pk=pending.pk).update(status='pending')
        Banner.objects.create(
            placement='feed',
            image='b.png',
            url='https://example.com',
            advertiser=self.classic,
            starts_at=timezone.now() - timedelta(days=1),
            ends_at=timezone.now() + timedelta(days=1),
        )
        data = client_for().get('/api/pakmedia/feed/?type=question').json()
        self.assertEqual([c['kind'] for c in data['results'][:3]], ['post', 'post', 'banner'])
        self.assertIn('cursor=', data['next'])
        second = client_for().get(data['next']).json()
        titles = [c['title'] for c in data['results'] + second['results'] if c['kind'] == 'post']
        self.assertEqual(len(titles), 22)
        self.assertNotIn('secret', titles)
        empty = client_for().get(f'/api/pakmedia/feed/?category={self.category.pk}').json()
        self.assertEqual(empty['results'], [])

    def test_detail_shows_comments_and_hides_unpublished(self):
        post = self.question()
        services.add_comment(self.classic_user, post, 'Voici')
        data = client_for().get(f'/api/pakmedia/posts/{post.slug}/').json()
        self.assertEqual(data['comments'][0]['body'], 'Voici')
        services.hide(post)
        self.assertEqual(client_for().get(f'/api/pakmedia/posts/{post.slug}/').status_code, 404)

    def test_banners_by_placement_and_dates(self):
        now = timezone.now()
        for placement, end in (('sidebar', 1), ('sidebar', -1), ('feed', 1)):
            Banner.objects.create(
                placement=placement,
                image='b.png',
                url='https://example.com',
                advertiser=self.classic,
                starts_at=now - timedelta(days=2),
                ends_at=now + timedelta(days=end),
            )
        response = client_for().get('/api/pakmedia/banners/?placement=sidebar')
        self.assertEqual(len(response.json()), 1)


class CommentAndMessageTests(Base):
    def test_comments_by_suppliers_and_author_only(self):
        post = self.question()
        url = f'/api/pakmedia/posts/{post.pk}/comments/'
        users = (self.classic_user, self.premium_user, self.buyer, make_user('other'))
        codes = [client_for(u).post(url, {'body': 'x'}).status_code for u in users]
        self.assertEqual(codes, [201, 201, 201, 403])

    def test_private_contact_is_premium_only_and_notifies_buyer(self):
        post = self.question()
        url = f'/api/pakmedia/posts/{post.pk}/private/'
        self.assertEqual(client_for(self.classic_user).post(url, {'body': 'x'}).status_code, 403)
        first = client_for(self.premium_user).post(url, {'body': 'Bonjour'})
        again = client_for(self.premium_user).post(url, {'body': 'Relance'})
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(first.data['threadId'], again.data['threadId'])
        self.assertEqual(
            AppNotification.objects.filter(user=self.buyer, kind='pakmedia_message').count(), 2
        )

    def test_thread_messages_are_private_to_participants(self):
        thread = services.start_thread(self.premium_user, self.question(), 'Bonjour')
        url = f'/api/pakmedia/threads/{thread.pk}/messages/'
        self.assertEqual(client_for(self.buyer).post(url, {'body': 'Oui'}).status_code, 201)
        self.assertEqual(len(client_for(self.premium_user).get(url).json()), 2)
        for outsider in (self.classic_user, make_user('other')):
            self.assertEqual(client_for(outsider).get(url).status_code, 404)
            self.assertEqual(client_for(outsider).post(url, {'body': 'x'}).status_code, 404)
        self.assertEqual(client_for().get(url).status_code, 401)


class SeoAndAdminTests(Base):
    def test_seo_page_has_meta_and_json_ld(self):
        post = self.question('</script><b>x</b>')
        html = self.client.get(f'/pakmedia/{post.slug}/').content.decode()
        for expected in ('<title>', 'name="description"', 'og:title', '"@type": "QAPage"'):
            self.assertIn(expected, html)
        self.assertNotIn('</script><b>', html)

    def test_sitemap_lists_published_posts_only(self):
        shown, hidden = self.question('visible'), self.question('cache')
        services.hide(hidden)
        xml = self.client.get('/sitemap.xml').content.decode()
        self.assertIn(shown.slug, xml)
        self.assertNotIn(hidden.slug, xml)

    def test_admin_can_hide_and_publish(self):
        post = self.question()
        self.client.force_login(
            User.objects.create_superuser('root', 'root@example.com', 'x')
        )
        for action, expected in (('hide_selected', 'hidden'), ('publish_selected', 'published')):
            self.client.post(
                '/admin/pakmedia/post/', {'action': action, '_selected_action': [post.pk]}
            )
            post.refresh_from_db()
            self.assertEqual(post.status, expected)
