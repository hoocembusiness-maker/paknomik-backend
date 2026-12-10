"""PakMedia business rules. Views only parse input and call these."""

import uuid

from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from rest_framework.exceptions import PermissionDenied, ValidationError

from pakmedia.models import (
    MAX_IMAGES,
    Banner,
    Comment,
    Post,
    PostImage,
    PrivateMessage,
    PrivateThread,
)
from user.models import AppNotification, Supplier

PLAN_CLASSIC = 'Classic'
PLAN_PREMIUM = 'Premium'
COMMUNITY_QUOTA = {PLAN_CLASSIC: 2, PLAN_PREMIUM: 10}
PREMIUM_SUBSCRIPTIONS = {'Extra', 'Gold'}


def plan_for(supplier) -> str:
    """Premium = a non-expired Extra or Gold subscription; everything else is Classic."""
    if supplier.subscription_type not in PREMIUM_SUBSCRIPTIONS:
        return PLAN_CLASSIC
    end = supplier.subscription_end_date
    if end is not None and end < timezone.now():
        return PLAN_CLASSIC
    return PLAN_PREMIUM


def require_verified(user):
    if not user.email_verified:
        raise PermissionDenied(
            {'error': 'Vérifiez votre adresse e-mail.', 'code': 'email_not_verified'}
        )


def _create_post(**fields) -> Post:
    post = Post.objects.create(slug=uuid.uuid4().hex, **fields)
    base = slugify(post.title)[:200] or 'post'
    post.slug = f'{base}-{post.pk}'
    post.save(update_fields=['slug'])
    return post


def publish(post):
    post.status = Post.Status.PUBLISHED
    post.hidden_by_admin = False
    post.published_at = post.published_at or timezone.now()
    post.save(update_fields=['status', 'hidden_by_admin', 'published_at'])


def hide(post):
    post.status = Post.Status.HIDDEN
    post.hidden_by_admin = True
    post.save(update_fields=['status', 'hidden_by_admin'])


def quota_for(supplier) -> dict:
    plan = plan_for(supplier)
    month_start = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = Post.objects.filter(
        supplier=supplier, type=Post.Type.COMMUNITY, created_at__gte=month_start
    ).count()
    limit = COMMUNITY_QUOTA[plan]
    return {'plan': plan, 'used': used, 'limit': limit, 'remaining': max(0, limit - used)}


def _attach_images(post, images):
    for position, image in enumerate(images[:MAX_IMAGES], start=1):
        PostImage.objects.create(post=post, image=image, position=position)


@transaction.atomic
def create_community_post(user, *, images=(), **fields) -> Post:
    require_verified(user)
    # The row lock serialises concurrent publications of the same supplier.
    supplier = Supplier.objects.select_for_update().get(pk=user.supplier_id)
    quota = quota_for(supplier)
    if quota['remaining'] <= 0:
        raise PermissionDenied(
            {
                'error': (
                    f"Quota atteint : {quota['limit']} publications communautaires par mois "
                    f"avec l'offre {quota['plan']}."
                ),
                'code': 'quota_reached',
            }
        )
    fields.setdefault('wilaya', supplier.wilaya)
    post = _create_post(type=Post.Type.COMMUNITY, author=user, supplier=supplier, **fields)
    _attach_images(post, list(images))
    publish(post)
    return post


@transaction.atomic
def create_question(user, *, images=(), **fields) -> Post:
    require_verified(user)
    fields.pop('community_kind', None)
    post = _create_post(type=Post.Type.QUESTION, author=user, **fields)
    _attach_images(post, list(images))
    # No moderation flag exists: pending questions are published immediately.
    publish(post)
    return post


@transaction.atomic
def sync_product_post(product):
    """Mirror a product into its PakMedia post. Never counts against the quota."""
    post = Post.objects.filter(product=product).first()
    supplier = product.supplier
    visible = product.is_active and supplier.is_active and not supplier.is_ghost
    if post is None:
        author = supplier.users.order_by('id').first()
        # A catalogue-only supplier has no account to sign the post.
        if author is None or not visible:
            return None
        post = _create_post(
            type=Post.Type.PRODUCT,
            author=author,
            supplier=supplier,
            product=product,
            title=product.name[:200],
        )
    post.title = product.name[:200]
    post.body = (product.description or '')[:5000]
    post.category = product.subcategory or product.category
    post.wilaya = supplier.wilaya
    if not visible or post.hidden_by_admin:
        post.status = Post.Status.HIDDEN
    else:
        post.status = Post.Status.PUBLISHED
        post.published_at = post.published_at or timezone.now()
    post.save(
        update_fields=['title', 'body', 'category', 'wilaya', 'status', 'published_at']
    )
    sync_product_images(post)
    return post


def sync_product_images(post):
    names = [image.image.name for image in post.product.images.all()[:MAX_IMAGES]]
    if names == [image.image.name for image in post.images.all()]:
        return
    post.images.all().delete()
    _attach_images(post, names)


def add_comment(user, post, body) -> Comment:
    require_verified(user)
    if not (user.supplier_id or user.pk == post.author_id):
        raise PermissionDenied(
            {'error': "Seuls les fournisseurs et l'auteur peuvent commenter."}
        )
    return Comment.objects.create(post=post, author=user, body=body)


def _require_premium_supplier(user):
    if not user.supplier_id or plan_for(user.supplier) != PLAN_PREMIUM:
        raise PermissionDenied(
            {'error': 'La messagerie privée est réservée à Premium.', 'code': 'premium_required'}
        )


@transaction.atomic
def start_thread(user, post, body) -> PrivateThread:
    require_verified(user)
    _require_premium_supplier(user)
    if post.type != Post.Type.QUESTION or post.author.supplier_id:
        raise ValidationError({'error': "Seule une question d'acheteur permet de le contacter."})
    thread, _ = PrivateThread.objects.get_or_create(
        post=post, supplier=user.supplier, defaults={'buyer': post.author}
    )
    send_message(user, thread, body)
    return thread


def threads_for(user):
    """Threads the user takes part in, as buyer or as a member of the supplier."""
    mine = PrivateThread.objects.filter(buyer=user)
    if user.supplier_id:
        mine = mine | PrivateThread.objects.filter(supplier_id=user.supplier_id)
    return mine


@transaction.atomic
def send_message(user, thread, body) -> PrivateMessage:
    require_verified(user)
    from_buyer = user.pk == thread.buyer_id
    if not from_buyer:
        _require_premium_supplier(user)
    message = PrivateMessage.objects.create(thread=thread, sender=user, body=body)
    if not from_buyer:
        AppNotification.objects.create(
            user=thread.buyer,
            kind=AppNotification.Kind.PAKMEDIA_MESSAGE,
            title=f'Message de {thread.supplier.company_name}'[:255],
            body=body[:500],
            link=f'/pakmedia/threads/{thread.pk}',
        )
    return message


def active_banners(placement):
    now = timezone.now()
    return Banner.objects.filter(
        placement=placement, is_active=True, starts_at__lte=now, ends_at__gt=now
    )


def published_posts():
    return (
        Post.objects.filter(status=Post.Status.PUBLISHED)
        .select_related('author', 'supplier', 'category', 'product')
        .prefetch_related('images')
    )
