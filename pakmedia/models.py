from django.conf import settings
from django.db import models

MAX_IMAGES = 4


class Post(models.Model):
    class Type(models.TextChoices):
        PRODUCT = 'product', 'Produit'
        COMMUNITY = 'community', 'Communauté'
        QUESTION = 'question', "Question d'achat"
        ARTICLE = 'article', 'Article'

    class Status(models.TextChoices):
        PENDING = 'pending', 'En attente'
        PUBLISHED = 'published', 'Publié'
        HIDDEN = 'hidden', 'Masqué'

    class CommunityKind(models.TextChoices):
        PRODUCT_NEWS = 'product_news', 'Nouveauté produit'
        COMPANY_UPDATE = 'company_update', "Actualité d'entreprise"
        AVAILABILITY = 'availability', 'Disponibilité'
        ANNOUNCEMENT = 'announcement', 'Annonce'
        PACKAGING_INFO = 'packaging_info', 'Information emballage'

    type = models.CharField(max_length=16, choices=Type.choices)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pakmedia_posts'
    )
    supplier = models.ForeignKey(
        'user.Supplier',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='pakmedia_posts',
    )
    product = models.OneToOneField(
        'user.Product',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='pakmedia_post',
    )
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=240, unique=True)
    body = models.TextField(max_length=5000, blank=True)
    category = models.ForeignKey(
        'user.Category',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pakmedia_posts',
    )
    wilaya = models.CharField(max_length=100, null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    # Keeps a product re-save from republishing a post an admin has hidden.
    hidden_by_admin = models.BooleanField(default=False)
    community_kind = models.CharField(
        max_length=20, choices=CommunityKind.choices, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-published_at', '-id']
        indexes = [
            models.Index(
                fields=['status', 'type', '-published_at'], name='pakmedia_feed_idx'
            )
        ]

    def __str__(self):
        return self.title


class PostImage(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='pakmedia/')
    position = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ['position']
        constraints = [
            models.CheckConstraint(
                check=models.Q(position__gte=1, position__lte=MAX_IMAGES),
                name='pakmedia_image_position_1_4',
            ),
            models.UniqueConstraint(
                fields=['post', 'position'], name='pakmedia_image_unique_position'
            ),
        ]

    def __str__(self):
        return f'Image {self.position} of post {self.post_id}'


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pakmedia_comments'
    )
    body = models.TextField(max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'Comment {self.pk} on post {self.post_id}'


class PrivateThread(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='threads')
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pakmedia_threads'
    )
    supplier = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='pakmedia_threads'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['post', 'supplier'], name='pakmedia_thread_post_supplier'
            )
        ]

    def __str__(self):
        return f'Thread {self.pk} on post {self.post_id}'


class PrivateMessage(models.Model):
    thread = models.ForeignKey(PrivateThread, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='pakmedia_messages'
    )
    body = models.TextField(max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'Message {self.pk} in thread {self.thread_id}'


class Banner(models.Model):
    """Paid placement, independent from any subscription."""

    class Placement(models.TextChoices):
        FEED = 'feed', 'Fil'
        SIDEBAR = 'sidebar', 'Colonne latérale'

    placement = models.CharField(max_length=16, choices=Placement.choices)
    image = models.ImageField(upload_to='pakmedia/banners/')
    url = models.URLField(max_length=500)
    advertiser = models.ForeignKey(
        'user.Supplier', on_delete=models.CASCADE, related_name='pakmedia_banners'
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['starts_at', 'id']

    def __str__(self):
        return f'{self.placement} banner for {self.advertiser_id}'
