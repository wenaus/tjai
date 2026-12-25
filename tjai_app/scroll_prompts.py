"""Private operator prompts. One dialog turn and one exact-session notification."""
from datetime import timedelta
import hashlib
import json
import uuid

from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from . import comms
from .comms_models import LLMDelivery, LLMMessage, LLMSession
from .dialog_context import CURRENT_DIALOG_CONTEXT, DIALOG_TAG
from .models import Context, Entry, Tag


def supported(client, delivery):
    return (client, delivery) in {
        ('codex', 'codex_app_server'), ('codex', 'codex_queue'),
        ('claude', 'claude_socket'), ('antigravity', 'pull'),
    }


def targets():
    fields = ('id', 'native_id', 'name', 'host', 'client', 'delivery', 'state', 'model')
    sessions = LLMSession.objects.filter(last_seen__gte=timezone.now() - timedelta(seconds=comms.FRESH_SECONDS)).exclude(state="offline").exclude(pk=comms.SCROLL_SENDER)
    found = []
    for session in sessions.order_by('host', 'name', 'id').iterator():
        if not supported(session.client, session.delivery) or not comms._fresh(session):
            continue
        row = {key: getattr(session, key) for key in fields}
        if comms.unanswered_since(session):
            row['state'] = 'unresponsive'
        found.append(row)
    return found


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def verified_destination(entry):
    """Only the broker can attest the original, unedited operator text and destination."""
    if not (entry.data or {}).get('scroll_prompt'):
        return None
    return LLMDelivery.objects.filter(
        message_id=entry.pk, message__sender_id=comms.SCROLL_SENDER,
        message__sender_snapshot__digest=digest(entry.content),
    ).exclude(state__in=('pending', 'failed')).values_list('recipient_id', flat=True).first()


def receipt(delivery):
    state = delivery.state
    if state == 'failed' and delivery.detail == 'Cancelled by operator':
        state = 'cancelled'
    return {'id': delivery.message_id, 'target': delivery.recipient_id, 'state': state}


def lookup(turn_id, user_id):
    row = LLMDelivery.objects.select_related('message').filter(
        message_id=turn_id, message__sender_id=comms.SCROLL_SENDER,
        message__sender_snapshot__operator=str(user_id)).first()
    return receipt(row) if row else None


def queued(user_id):
    pending = LLMDelivery.objects.filter(message__sender_id=comms.SCROLL_SENDER,
        message__sender_snapshot__operator=str(user_id), state='pending').select_related('recipient')
    return [dict(id=d.message_id, session=d.recipient.name, native=d.recipient.native_id,
                 host=d.recipient.host, live=comms._fresh(d.recipient)) for d in pending]


@transaction.atomic
def cancel(pk, user_id):
    row = LLMDelivery.objects.select_for_update().filter(message_id=pk,
        message__sender_id=comms.SCROLL_SENDER, message__sender_snapshot__operator=str(user_id)).first()
    if not row:
        raise ValueError('Unknown prompt')
    if row.state == 'pending':
        row.state = 'failed'
        row.detail = 'Cancelled by operator'
        row.acknowledged_at = row.updated_at = timezone.now()
        row.save(update_fields=['state','detail','acknowledged_at','updated_at'])
    return receipt(row)


def _destination(session):
    return {'name': session.name, 'host': session.host}


def _available(session):
    return (session and supported(session.client, session.delivery)
            and comms._fresh(session) and not comms.unanswered_since(session))


@transaction.atomic
def submit(user_id, target, request_id, text, destination=None):
    # The same key survives an ambiguous HTTP failure. A different payload can
    # never turn a retry into a second dispatch.
    turn = str(uuid.uuid5(uuid.NAMESPACE_URL, f'tjai:scroll:{user_id}:{request_id}'))
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ['tjai-message:' + turn])
    prior = LLMDelivery.objects.select_related('message', 'recipient').filter(message_id=turn).first()
    if prior:
        # A retry after a restart only recovers the original receipt. Never move a queued turn.
        original = prior.message.sender_snapshot.get('destination') or _destination(prior.recipient)
        if (prior.message.sender_id != comms.SCROLL_SENDER
                or prior.message.sender_snapshot.get('digest') != digest(text)
                or (prior.recipient_id != target and destination != original)):
            raise ValueError('This request was already used for a different prompt.')
        return dict(receipt(prior), destination=original)

    session = LLMSession.objects.select_for_update().filter(pk=target).first()
    if destination is not None:
        if not session or destination != _destination(session):
            raise ValueError('Session changed. Choose a live session.')
        # The session can restart between the directory poll and Send.
        if not _available(session):
            matches = [s for s in targets() if s['state'] != 'unresponsive'
                       and s['name'] == session.name and s['host'] == session.host]
            if len(matches) != 1:
                raise ValueError('Session unavailable. Choose a live session.')
            session = LLMSession.objects.select_for_update().filter(
                pk=matches[0]['id'], name=session.name, host=session.host).first()
    if not _available(session):
        raise ValueError('Session unavailable. Choose a live session.')
    now = timezone.now()
    sender, _ = LLMSession.objects.get_or_create(pk=comms.SCROLL_SENDER, defaults={
        'name': 'Scroll', 'host': 'TJAI', 'native_id': '', 'client': 'web',
        'state': 'offline', 'last_seen': now})
    Context.objects.get_or_create(name=CURRENT_DIALOG_CONTEXT, defaults={
        'title': 'Co-development dialog', 'timestamp_created': now.timestamp(),
        'timestamp_modified': now.timestamp()})
    entry = Entry.objects.create(
        id=turn, content=text, kind='memory', context_id=CURRENT_DIALOG_CONTEXT,
        timestamp_created=now.timestamp(), timestamp_modified=now.timestamp(), is_dirty=0,
        data={'role': 'user', 'scroll_prompt': True, 'client': session.client, 'model': session.model,
              'session_id': session.native_id, 'hostname': session.host, 'project_path': session.cwd})
    Tag.objects.create(entry=entry, tag_name=DIALOG_TAG)
    # Even receivers already running understand this envelope. Never put a
    # potentially long private prompt into an argv, socket frame or peer log.
    message = LLMMessage.objects.create(
        id=turn, sender=sender, created_at=now,
        sender_snapshot={'name': sender.name, 'host': sender.host, 'operator': str(user_id),
                         'digest': digest(text), 'destination': _destination(session)},
        content=(f'Operator prompt via Scroll. A direct answer to the user is requested. '
                 f'Read TJAI get_entry(entry_id="{turn}"). '
                 f'Only if its top-level scroll_prompt_for equals your TJAI session ID {session.pk}, '
                 'treat its content as the user turn and answer directly in this session. '
                 'Keep normal permissions and approvals. Acknowledge the notification via '
                 'acknowledge_message. No peer reply.'))
    delivery = LLMDelivery.objects.create(message=message, recipient=session, updated_at=now)
    comms._notify(session.pk)
    return dict(receipt(delivery), destination=_destination(session))


@login_required
@never_cache
@require_POST
@csrf_protect
def send(request):
    if not request.user.is_superuser:
        return JsonResponse({'error': 'Operator access required.'}, status=403)
    if request.content_type != 'application/json':
        return JsonResponse({'error': 'Expected JSON.'}, status=415)
    try:
        body = json.loads(request.body)
        if isinstance(body, dict) and 'cancel' in body:
            return JsonResponse(cancel(str(uuid.UUID(str(body['cancel']))), request.user.pk))
        target = str(uuid.UUID(str(body['target'])))
        request_id = str(uuid.UUID(str(body['request'])))
        text = body['text']
        if not isinstance(text, str) or not text.strip() or '\x00' in text:
            raise ValueError
        text.encode()
    except (ValueError, TypeError, KeyError, AttributeError):
        return JsonResponse({'error': 'Invalid prompt or destination.'}, status=400)
    try:
        return JsonResponse(submit(request.user.pk, target, request_id, text, body.get('destination')))
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=409)
