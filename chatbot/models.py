import uuid

from django.conf import settings
from django.db import models


class Conversation(models.Model):
    """One chat thread. Anonymous visitors are identified by the secret `token`."""

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        HANDOFF = 'handoff', 'With human agent'
        CLOSED = 'closed', 'Closed'

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)  # bearer secret for guests
    customer = models.ForeignKey('customers.Customer', null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name='chat_conversations')
    channel = models.CharField(max_length=20, default='web')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    language = models.CharField(max_length=10, blank=True)
    sentiment = models.SmallIntegerField(default=0, help_text='-2 angry .. +2 happy; last detected')
    csat = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        indexes = [models.Index(fields=['customer', 'status']), models.Index(fields=['status', 'updated_at'])]

    def __str__(self):
        return f'Conversation {self.pk} ({self.status})'


class Message(models.Model):
    class Role(models.TextChoices):
        USER = 'user', 'Customer'
        ASSISTANT = 'assistant', 'Bot'
        AGENT = 'agent', 'Human agent'
        SYSTEM = 'system', 'System'

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    role = models.CharField(max_length=10, choices=Role.choices)
    content = models.TextField(blank=True)  # PII-masked before it is stored
    # Rich UI payload rendered by the widget: product cards, pending confirmations, cart actions.
    ui = models.JSONField(default=dict, blank=True)
    input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        indexes = [models.Index(fields=['conversation', 'id'])]


class ToolCallLog(models.Model):
    """Audit trail for every tool the model invokes (disputes, debugging, cost)."""
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='tool_calls')
    name = models.CharField(max_length=50)
    arguments = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    success = models.BooleanField(default=True)
    latency_ms = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class PendingAction(models.Model):
    """A state-changing action proposed by the model. It only runs when the *customer* clicks
    Confirm in the UI -- the model cannot confirm on its own behalf."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='pending_actions')
    tool = models.CharField(max_length=50)
    arguments = models.JSONField(default=dict)
    summary = models.CharField(max_length=300)
    expires_at = models.DateTimeField()
    executed_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class HandoffTicket(models.Model):
    conversation = models.OneToOneField(Conversation, on_delete=models.CASCADE, related_name='ticket')
    reason = models.TextField()
    priority = models.CharField(max_length=10, default='normal')  # normal | high (angry customer / payment issue)
    agent = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                              on_delete=models.SET_NULL, related_name='claimed_chat_tickets')
    claimed_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-priority', 'created_at']


class CartSnapshot(models.Model):
    """Server-side mirror of the browser cart (the real cart lives in Redux/localStorage).
    Synced by the widget so we can run abandoned-cart recovery."""
    conversation = models.OneToOneField(Conversation, on_delete=models.CASCADE, related_name='cart')
    items = models.JSONField(default=list)  # [{product, name, price, qty, slug, image}]
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    updated_at = models.DateTimeField(auto_now=True)
    nudge_step = models.PositiveSmallIntegerField(default=0)
    last_nudge_at = models.DateTimeField(null=True, blank=True)
    converted = models.BooleanField(default=False)


class KnowledgeDocument(models.Model):
    """Policy / FAQ chunks the bot must ground its answers in. Editable in admin."""
    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=200)
    body = models.TextField()
    url = models.CharField(max_length=300, blank=True)
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title
