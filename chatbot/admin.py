from django.contrib import admin

from .models import (CartSnapshot, Conversation, HandoffTicket, KnowledgeDocument, Message, PendingAction,
                     ToolCallLog)


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    fields = ('role', 'content', 'created_at')
    readonly_fields = fields
    can_delete = False


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ('id', 'customer', 'status', 'sentiment', 'csat', 'updated_at')
    list_filter = ('status', 'csat', 'channel')
    inlines = [MessageInline]
    readonly_fields = ('token',)


@admin.register(ToolCallLog)
class ToolCallLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'conversation', 'name', 'success', 'latency_ms')
    list_filter = ('name', 'success')


@admin.register(HandoffTicket)
class HandoffTicketAdmin(admin.ModelAdmin):
    list_display = ('id', 'conversation', 'priority', 'agent', 'created_at', 'resolved_at')
    list_filter = ('priority',)


@admin.register(KnowledgeDocument)
class KnowledgeDocumentAdmin(admin.ModelAdmin):
    list_display = ('title', 'slug', 'is_active', 'updated_at')
    prepopulated_fields = {'slug': ('title',)}


admin.site.register(CartSnapshot)
admin.site.register(PendingAction)
