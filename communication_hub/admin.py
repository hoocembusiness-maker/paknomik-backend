from django.contrib import admin

from communication_hub.models import Conversation


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    """Metadata only: message text is read through the audited API."""

    list_display = ('id', 'source_type', 'contact_label', 'status', 'last_message_at')
    list_filter = ('source_type', 'status')
    search_fields = ('contact_label', 'thread_key')
    readonly_fields = (
        'channel', 'source_type', 'thread_key', 'contact_user', 'supplier',
        'last_message_at', 'last_inbound_at',
    )

    def has_add_permission(self, request):
        return False
