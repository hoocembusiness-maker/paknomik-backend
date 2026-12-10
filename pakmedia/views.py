"""Server-rendered SEO page and sitemap."""

import json

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.text import Truncator

from pakmedia import services
from pakmedia.models import Post
from pakmedia.serializers import _display_name


def _public_url(path):
    return f"{settings.FRONTEND_URL.rstrip('/')}{path}"


def _json_ld(post, url, image, comments):
    base = {'@context': 'https://schema.org'}
    if post.type == Post.Type.PRODUCT:
        data = {
            **base,
            '@type': 'Product',
            'name': post.title,
            'description': post.body,
            'url': url,
        }
        if post.supplier:
            data['brand'] = {'@type': 'Brand', 'name': post.supplier.company_name}
    elif post.type == Post.Type.QUESTION:
        answers = [
            {
                '@type': 'Answer',
                'text': comment.body,
                'dateCreated': comment.created_at.isoformat(),
                'author': {'@type': 'Person', 'name': _display_name(comment.author)},
            }
            for comment in comments
        ]
        data = {
            **base,
            '@type': 'QAPage',
            'mainEntity': {
                '@type': 'Question',
                'name': post.title,
                'text': post.body,
                'answerCount': len(answers),
                'suggestedAnswer': answers,
            },
        }
    else:
        data = {
            **base,
            '@type': 'Article',
            'headline': post.title,
            'datePublished': post.published_at.isoformat() if post.published_at else None,
            'author': {'@type': 'Organization', 'name': _display_name(post.author)},
            'url': url,
        }
    if image:
        data['image'] = image
    # Escape so user text can never close the <script> element.
    text = json.dumps(data, ensure_ascii=False)
    return mark_safe(
        text.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    )


def post_page(request, slug):
    post = get_object_or_404(services.published_posts(), slug=slug)
    comments = list(post.comments.select_related('author__supplier'))
    url = _public_url(f'/pakmedia/{post.slug}/')
    first = next(iter(post.images.all()), None)
    image = request.build_absolute_uri(first.image.url) if first else ''
    return render(
        request,
        'pakmedia/post_detail.html',
        {
            'post': post,
            'comments': [(_display_name(c.author), c.body) for c in comments],
            'url': url,
            'image': image,
            'description': Truncator(' '.join(post.body.split()) or post.title).chars(160),
            'json_ld': _json_ld(post, url, image, comments),
        },
    )


def sitemap(request):
    rows = Post.objects.filter(status=Post.Status.PUBLISHED).values_list('slug', 'published_at')
    entries = ''.join(
        f"<url><loc>{escape(_public_url(f'/pakmedia/{slug}/'))}</loc>"
        + (f'<lastmod>{published.date().isoformat()}</lastmod>' if published else '')
        + '</url>'
        for slug, published in rows[:50000]
    )
    return HttpResponse(
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>',
        content_type='application/xml',
    )
