from rest_framework import serializers

from pakmedia.models import MAX_IMAGES, Banner, Comment, Post, PrivateMessage
from user.photo_uploads import clean_photos, sanitized_photos


def _display_name(user):
    """Never the email or username (which may be the email)."""
    if user.supplier_id:
        return user.supplier.company_name
    return user.company_name or user.first_name or 'Client Paknomik'


class PostSerializer(serializers.ModelSerializer):
    authorName = serializers.SerializerMethodField()
    supplierName = serializers.CharField(source='supplier.company_name', default=None)
    images = serializers.SerializerMethodField()
    productUrl = serializers.SerializerMethodField()
    communityKind = serializers.CharField(source='community_kind')
    publishedAt = serializers.DateTimeField(source='published_at')

    class Meta:
        model = Post
        fields = (
            'id', 'type', 'title', 'slug', 'body', 'category', 'wilaya', 'status',
            'communityKind', 'authorName', 'supplier', 'supplierName', 'images',
            'productUrl', 'publishedAt',
        )

    def get_authorName(self, post):
        return _display_name(post.author)

    def get_images(self, post):
        request = self.context.get('request')
        urls = [image.image.url for image in post.images.all()]
        return [request.build_absolute_uri(url) for url in urls] if request else urls

    def get_productUrl(self, post):
        return f'/product/{post.product_id}/' if post.product_id else None


class PostCreateSerializer(serializers.ModelSerializer):
    communityKind = serializers.ChoiceField(
        source='community_kind', choices=Post.CommunityKind.choices, required=False
    )
    body = serializers.CharField(max_length=5000)
    images = serializers.ListField(child=serializers.FileField(), required=False)

    class Meta:
        model = Post
        fields = ('title', 'body', 'category', 'wilaya', 'communityKind', 'images')

    def validate_images(self, files):
        if len(files) > MAX_IMAGES:
            raise serializers.ValidationError(f'{MAX_IMAGES} images maximum.')
        error = clean_photos(files)
        if error:
            raise serializers.ValidationError(error)
        return sanitized_photos(files)


class CommentSerializer(serializers.ModelSerializer):
    authorName = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)

    class Meta:
        model = Comment
        fields = ('id', 'body', 'authorName', 'createdAt')

    def get_authorName(self, comment):
        return _display_name(comment.author)


class MessageSerializer(serializers.ModelSerializer):
    mine = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source='created_at', read_only=True)

    class Meta:
        model = PrivateMessage
        fields = ('id', 'body', 'mine', 'createdAt')

    def get_mine(self, message):
        return message.sender_id == self.context['request'].user.pk


class BannerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Banner
        fields = ('id', 'placement', 'image', 'url')
