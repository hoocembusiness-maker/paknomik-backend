from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from pakmedia import services
from pakmedia.models import Post
from user.models import Product, ProductImage


@receiver(post_save, sender=Product, dispatch_uid='pakmedia_product_saved')
def product_saved(sender, instance, raw=False, **kwargs):
    if not raw:
        services.sync_product_post(instance)


@receiver(post_save, sender=ProductImage, dispatch_uid='pakmedia_image_saved')
@receiver(post_delete, sender=ProductImage, dispatch_uid='pakmedia_image_deleted')
def product_image_changed(sender, instance, raw=False, **kwargs):
    if raw:
        return
    # Queried by id: during a product cascade delete the post may already be gone.
    post = Post.objects.filter(product_id=instance.product_id).select_related('product').first()
    if post is not None:
        services.sync_product_images(post)
