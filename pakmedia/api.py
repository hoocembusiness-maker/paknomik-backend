from django.conf import settings
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.pagination import CursorPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from pakmedia import services
from pakmedia.models import Banner, Post
from pakmedia.serializers import (
    BannerSerializer,
    CommentSerializer,
    MessageSerializer,
    PostCreateSerializer,
    PostSerializer,
)
from user.api.throttles import (
    PakmediaFeedThrottle,
    PakmediaPostThrottle,
    PakmediaReplyThrottle,
)


class FeedPagination(CursorPagination):
    page_size = 20
    ordering = ('-published_at', '-id')


def _body(request):
    body = str(request.data.get('body') or '').strip()
    if not body or len(body) > 3000:
        raise ValidationError({'error': 'Message requis (3000 caractères maximum).'})
    return body


class FeedView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PakmediaFeedThrottle]

    def get(self, request):
        posts = services.published_posts()
        post_type = request.query_params.get('type')
        category = request.query_params.get('category')
        if post_type:
            posts = posts.filter(type=post_type)
        if category:
            if not category.isdigit():
                raise ValidationError({'error': 'category invalide.'})
            posts = posts.filter(category_id=category)
        paginator = FeedPagination()
        page = paginator.paginate_queryset(posts, request, view=self)
        context = {'request': request}
        banners = list(services.active_banners(Banner.Placement.FEED))
        every = settings.PAKMEDIA_BANNER_EVERY
        cards = []
        for index, post in enumerate(page, start=1):
            cards.append({'kind': 'post', **PostSerializer(post, context=context).data})
            if banners and index % every == 0:
                banner = banners[(index // every - 1) % len(banners)]
                cards.append({'kind': 'banner', **BannerSerializer(banner, context=context).data})
        return paginator.get_paginated_response(cards)


class PostCreateView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_throttles(self):
        # The daily limit concerns buyer questions; suppliers have a monthly quota.
        return [] if self.request.user.supplier_id else [PakmediaPostThrottle()]

    def post(self, request):
        services.require_verified(request.user)
        serializer = PostCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if request.user.supplier_id:
            if not data.get('community_kind'):
                raise ValidationError({'communityKind': 'Ce champ est requis.'})
            post = services.create_community_post(request.user, **data)
        else:
            post = services.create_question(request.user, **data)
        return Response(
            PostSerializer(post, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class PostDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, slug):
        post = get_object_or_404(services.published_posts(), slug=slug)
        data = PostSerializer(post, context={'request': request}).data
        comments = post.comments.select_related('author__supplier')
        data['comments'] = CommentSerializer(comments, many=True).data
        return Response(data)


class QuotaView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not request.user.supplier_id:
            raise PermissionDenied({'error': 'Compte fournisseur requis.'})
        return Response(services.quota_for(request.user.supplier))


class CommentCreateView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [PakmediaReplyThrottle]

    def post(self, request, pk):
        post = get_object_or_404(services.published_posts(), pk=pk)
        comment = services.add_comment(request.user, post, _body(request))
        return Response(CommentSerializer(comment).data, status=status.HTTP_201_CREATED)


class PrivateContactView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [PakmediaReplyThrottle]

    def post(self, request, pk):
        post = get_object_or_404(services.published_posts(), pk=pk)
        thread = services.start_thread(request.user, post, _body(request))
        return Response({'threadId': thread.pk}, status=status.HTTP_201_CREATED)


class ThreadMessagesView(APIView):
    permission_classes = [IsAuthenticated]

    def get_throttles(self):
        return [PakmediaReplyThrottle()] if self.request.method == 'POST' else []

    def get(self, request, pk):
        thread = get_object_or_404(services.threads_for(request.user), pk=pk)
        return Response(
            MessageSerializer(thread.messages.all(), many=True, context={'request': request}).data
        )

    def post(self, request, pk):
        thread = get_object_or_404(services.threads_for(request.user), pk=pk)
        message = services.send_message(request.user, thread, _body(request))
        return Response(
            MessageSerializer(message, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class BannerListView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PakmediaFeedThrottle]

    def get(self, request):
        placement = request.query_params.get('placement')
        if placement not in Banner.Placement.values:
            raise ValidationError({'error': "placement doit être 'feed' ou 'sidebar'."})
        banners = services.active_banners(placement)
        return Response(
            BannerSerializer(banners, many=True, context={'request': request}).data
        )
