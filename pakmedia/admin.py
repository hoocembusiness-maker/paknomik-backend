from django.contrib import admin

from pakmedia import services
from pakmedia.models import Banner, Comment, Post, PostImage


class PostImageInline(admin.TabularInline):
    model = PostImage
    extra = 0
    max_num = 4


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ('title', 'type', 'status', 'author', 'published_at')
    list_filter = ('status', 'type')
    search_fields = ('title', 'body', 'author__email')
    readonly_fields = ('status', 'hidden_by_admin', 'published_at')
    inlines = (PostImageInline,)
    actions = ('publish_selected', 'hide_selected')

    @admin.action(description='Publier les posts sélectionnés')
    def publish_selected(self, request, queryset):
        for post in queryset:
            services.publish(post)

    @admin.action(description='Masquer les posts sélectionnés')
    def hide_selected(self, request, queryset):
        for post in queryset:
            services.hide(post)


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ('post', 'author', 'created_at')
    search_fields = ('body',)


@admin.register(Banner)
class BannerAdmin(admin.ModelAdmin):
    list_display = ('advertiser', 'placement', 'starts_at', 'ends_at', 'is_active')
    list_filter = ('placement', 'is_active')
