"""PakMedia buyer questions and the public replies to them."""

from django.db import transaction

from communication_hub import ingest as hub
from communication_hub.models import Conversation, HubEntry
from pakmedia.models import Comment, Post

ENTRY_MODELS = (Post, Comment)
STATUS_MODELS = ()


def _conversation_for(post):
    conversation = hub.upsert_conversation(
        f'pmquestion:{post.pk}',
        source_type=Conversation.Source.PAKMEDIA_QUESTION,
        contact_user=post.author,
        contact_label=hub.user_label(post.author),
        subject=post.title[:255],
    )
    hub.add_link(conversation, post, label=post.title)
    hub.add_entry(
        conversation,
        post,
        direction=HubEntry.Direction.INBOUND,
        author=post.author,
        text=text(post),
        occurred_at=post.created_at,
    )
    return conversation


@transaction.atomic
def ingest(obj):
    post = obj if isinstance(obj, Post) else obj.post
    # Product, community and article posts are publications, not requests.
    if post.type != Post.Type.QUESTION:
        return
    conversation = _conversation_for(post)
    if isinstance(obj, Post):
        return
    hub.add_entry(
        conversation,
        obj,
        direction=(
            HubEntry.Direction.INBOUND
            if obj.author_id == post.author_id
            else HubEntry.Direction.OUTBOUND
        ),
        author=obj.author,
        text=obj.body,
        occurred_at=obj.created_at,
    )


def text(obj):
    if isinstance(obj, Post):
        return f'{obj.title}\n\n{obj.body}'.strip()
    return obj.body


def backfill():
    yield from Post.objects.filter(type=Post.Type.QUESTION).select_related('author').order_by('id')
    yield from Comment.objects.filter(post__type=Post.Type.QUESTION).select_related(
        'post__author', 'author'
    ).order_by('id')
