import logging
from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from chatbot.models import CartSnapshot, Conversation, HandoffTicket, Message, PendingAction
from chatbot.services import guardrails, llm, tools as T

log = logging.getLogger(__name__)
HOURLY_USER_MSG_CAP = 40  # per conversation: hard stop on LLM cost abuse by anonymous clients


def _customer(request):
    u = request.user
    if u and u.is_authenticated:
        return getattr(u, 'customer', None)
    return None


def _conversation(request, pk):
    """Access control: the secret conversation token (guests) or ownership (signed-in).
    Anything else is a 404 so ids can't be probed."""
    conv = get_object_or_404(Conversation, pk=pk)
    customer = _customer(request)
    token = request.headers.get('X-Chat-Token', '')
    if conv.customer_id:
        if not customer or conv.customer_id != customer.id:
            if str(conv.token) != token:
                raise_404()
    elif str(conv.token) != token:
        raise_404()
    if customer and not conv.customer_id:  # adopt the guest chat on login
        conv.customer = customer
        conv.save(update_fields=['customer'])
    return conv


def raise_404():
    from django.http import Http404
    raise Http404


def _msg(m):
    return {'id': m.id, 'role': m.role, 'content': m.content, 'ui': m.ui, 'created_at': m.created_at.isoformat()}


def _state(conv, messages):
    return {'id': conv.pk, 'token': str(conv.token), 'status': conv.status, 'csat': conv.csat,
            'messages': [_msg(m) for m in messages]}


class ConversationView(APIView):
    """POST: start a conversation, or resume {id, token} / the signed-in customer's latest active one."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'chatbot_start'

    def post(self, request):
        customer = _customer(request)
        conv = None
        if request.data.get('id'):
            try:
                conv = _conversation(request, request.data['id'])
            except Exception:
                conv = None
        if conv is None and customer:
            conv = (Conversation.objects.filter(customer=customer).exclude(status='closed')
                    .order_by('-updated_at').first())
        if conv is None or conv.status == 'closed':
            conv = Conversation.objects.create(customer=customer)
            Message.objects.create(conversation=conv, role='assistant', content=(
                f"Hi{' ' + customer.user.first_name if customer and customer.user.first_name else ''}! "
                "I'm the SoundWave assistant. I can help you find speakers, amps and head units, track an "
                "order, or sort out a return. What are you looking for?"))
        return Response(_state(conv, conv.messages.order_by('-id')[:50][::-1]))


class MessageView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'chatbot'

    def get(self, request, pk):
        """Poll for new messages (agent replies during handoff)."""
        conv = _conversation(request, pk)
        after = int(request.query_params.get('after', 0) or 0)
        msgs = conv.messages.filter(id__gt=after).order_by('id')[:50]
        return Response({'status': conv.status, 'messages': [_msg(m) for m in msgs]})

    def post(self, request, pk):
        conv = _conversation(request, pk)
        text = guardrails.clean_user_input(request.data.get('message', ''))
        if not text:
            return Response({'error': 'Empty message'}, status=400)
        if conv.status == 'closed':
            return Response({'error': 'Conversation closed'}, status=409)
        recent = conv.messages.filter(role='user', created_at__gte=timezone.now() - timedelta(hours=1)).count()
        if recent >= HOURLY_USER_MSG_CAP:
            return Response({'error': 'Too many messages. Please try again later.'}, status=429)

        user_msg = Message.objects.create(conversation=conv, role='user', content=guardrails.mask_pii(text))
        new = [user_msg]
        score = guardrails.sentiment_score(text)
        if score:
            conv.sentiment = score
            conv.save(update_fields=['sentiment', 'updated_at'])

        ctx = T.Ctx(conversation=conv, customer=_customer(request))
        if conv.status == 'handoff':  # a human owns this chat: the bot stays out
            return Response({'status': conv.status, 'messages': [_msg(m) for m in new]})

        if score <= -2:  # very upset: skip the model, route to a person now
            T.escalate_to_human(ctx, f'Customer very upset: "{user_msg.content[:200]}"', 'high')
            out = {'text': "I'm sorry about this experience. I've passed your chat to a team member "
                           "who will reply here shortly.", 'ui': {}, 'input_tokens': 0, 'output_tokens': 0}
        else:
            out = llm.reply(ctx, user_msg.content)
        conv.refresh_from_db(fields=['status'])  # the model may have escalated
        bot = Message.objects.create(conversation=conv, role='assistant', content=guardrails.mask_pii(out['text']),
                                     ui=out['ui'], input_tokens=out['input_tokens'],
                                     output_tokens=out['output_tokens'])
        new.append(bot)
        return Response({'status': conv.status, 'messages': [_msg(m) for m in new]})


class ActionView(APIView):
    """Customer presses Confirm / Cancel on a proposed action."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'chatbot'

    def post(self, request, pk, action_id, verb):
        if verb not in ('confirm', 'cancel'):
            return Response(status=404)
        conv = _conversation(request, pk)
        customer = _customer(request)
        with transaction.atomic():
            pa = get_object_or_404(PendingAction.objects.select_for_update(), pk=action_id, conversation=conv)
            if pa.executed_at or pa.expires_at < timezone.now():
                return Response({'error': 'This action has expired or was already handled.'}, status=409)
            if verb == 'cancel':
                pa.executed_at, pa.result = timezone.now(), {'cancelled': True}
                pa.save()
                result, text = {'cancelled': True}, 'No problem, I have cancelled that request.'
            else:
                if not customer:
                    return Response({'error': 'Please sign in to confirm.'}, status=401)
                result = T.execute_pending(T.Ctx(conversation=conv, customer=customer), pa)
                pa.executed_at, pa.result = timezone.now(), result
                pa.save()
                text = ('Done. ' + (f"Return {result['return_number']} created; we will email you the next steps."
                                    if 'return_number' in result else
                                    f"Order {result['order_number']} is cancelled.")
                        if result.get('ok') else f"I couldn't complete that: {result.get('error', 'unknown error')}")
        m = Message.objects.create(conversation=conv, role='assistant', content=text)
        return Response({'result': result, 'message': _msg(m)})


class CartSyncView(APIView):
    """Widget mirrors the Redux cart here so abandoned-cart recovery can work."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'chatbot'

    def put(self, request, pk):
        conv = _conversation(request, pk)
        items = [{'product': int(i['product']), 'name': str(i.get('name', ''))[:120],
                  'price': float(i.get('price', 0)), 'qty': int(i.get('qty', 1)),
                  'slug': str(i.get('slug', ''))[:200]}
                 for i in (request.data.get('items') or [])[:30] if str(i.get('product', '')).isdigit()]
        subtotal = sum(i['price'] * i['qty'] for i in items)
        snap, _ = CartSnapshot.objects.get_or_create(conversation=conv)
        if items != snap.items:
            snap.items, snap.subtotal, snap.nudge_step = items, subtotal, 0  # changed cart restarts the ladder
        snap.converted = bool(request.data.get('converted')) or not items
        snap.save()
        return Response(status=204)


class FeedbackView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, pk):
        conv = _conversation(request, pk)
        try:
            score = int(request.data.get('rating'))
        except (TypeError, ValueError):
            return Response({'error': 'rating 1-5 required'}, status=400)
        if not 1 <= score <= 5:
            return Response({'error': 'rating 1-5 required'}, status=400)
        conv.csat = score
        conv.save(update_fields=['csat'])
        return Response(status=204)


# ───────────────────────── staff: human handoff ─────────────────────────
class TicketListView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        qs = (HandoffTicket.objects.filter(resolved_at__isnull=True)
              .select_related('conversation__customer__user', 'agent').order_by('-priority', 'created_at'))
        return Response([{
            'id': t.id, 'conversation_id': t.conversation_id, 'reason': t.reason, 'priority': t.priority,
            'agent': t.agent.get_full_name() or t.agent.username if t.agent else None,
            'mine': t.agent_id == request.user.id,
            'customer': t.conversation.customer.user.email if t.conversation.customer else 'Guest',
            'waiting_minutes': int((timezone.now() - t.created_at).total_seconds() // 60),
            'created_at': t.created_at.isoformat()} for t in qs])


class TicketThreadView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        t = get_object_or_404(HandoffTicket, pk=pk)
        after = int(request.query_params.get('after', 0) or 0)
        return Response({'ticket': t.id, 'resolved': bool(t.resolved_at),
                         'messages': [_msg(m) for m in t.conversation.messages.filter(id__gt=after)]})

    def post(self, request, pk):
        """Agent reply. Auto-claims an unclaimed ticket; refuses if another agent owns it."""
        t = get_object_or_404(HandoffTicket, pk=pk, resolved_at__isnull=True)
        if t.agent_id not in (None, request.user.id):
            return Response({'error': 'Claimed by another agent'}, status=409)
        text = guardrails.clean_user_input(request.data.get('message', ''))
        if not text:
            return Response({'error': 'Empty message'}, status=400)
        if not t.agent_id:
            t.agent, t.claimed_at = request.user, timezone.now()
            t.save(update_fields=['agent', 'claimed_at'])
        m = Message.objects.create(conversation=t.conversation, role='agent', content=text,
                                   ui={'agent_name': request.user.first_name or 'Support'})
        t.conversation.save(update_fields=['updated_at'])
        return Response(_msg(m), status=201)


class TicketResolveView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk):
        t = get_object_or_404(HandoffTicket, pk=pk, resolved_at__isnull=True)
        t.resolved_at = timezone.now()
        t.save(update_fields=['resolved_at'])
        t.conversation.status = 'active'  # bot takes over again
        t.conversation.save(update_fields=['status', 'updated_at'])
        Message.objects.create(conversation=t.conversation, role='system',
                               content='The agent has closed this ticket. I am here if you need anything else.')
        return Response(status=204)
