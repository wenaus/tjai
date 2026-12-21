"""TJAI peer directory/mailbox services; peers retain the operator's MCP trust boundary.

Session IDs are provenance asserted by authenticated operator clients, not
independent proof of model identity. Peer messages never authorize actions.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
import json
import re
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from .comms_models import LLMDelivery, LLMMessage, LLMSession


FRESH_SECONDS = 90
# An offline mailbox identity reserved for the authenticated web composer.
# Registered clients always have UUIDv5 IDs. No MCP caller may send as Scroll.
SCROLL_SENDER = "c02e886b-d59a-4280-b1aa-4890c3590aaa"
PROMPT_TTL = timedelta(minutes=5)
SESSION_STATES = {"idle", "active", "unknown", "offline"}
# A name that already ends in an explicit instance number is a choice, not a base to number.
_NUMBERED_NAME_RE = re.compile(r".+-\d+$")
DELIVERY_STATES = {"pending", "written_to_transport", "accepted_by_client", "queued_in_client", "uncertain", "failed", "acknowledged"}


def _uuid(value):
    return str(uuid.UUID(value))


def _text(value, field, maximum, required=True):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f"{field} must be {'nonempty ' if required else ''}text, at most {maximum} characters")
    return value


# A receiver heartbeats whether or not a model is behind it (an owning Codex app-server outlives its
# conversation), so a fresh heartbeat proves only the receiver. On 2026-10-31 max-1 had heartbeated
# "active" for twelve days after its model last acted: every peer saw it online, and 88 messages sat with
# its client, never considered. Online therefore also needs the model to answer: mail handed to the
# client more than UNANSWERED ago, with no sign of the model since (an acknowledgment, a message it sent,
# an assistant turn of its own in the dialog), makes the session unanswering, and so not online.
UNANSWERED = timedelta(minutes=30)
HANDED = ("written_to_transport", "accepted_by_client")


def _oldest_unanswered(row, since):
    rows = LLMDelivery.objects.filter(recipient_id=row.id, state__in=HANDED,
                                      updated_at__lt=timezone.now() - UNANSWERED)
    if since is not None:
        rows = rows.filter(updated_at__gt=since)
    return rows.order_by("updated_at").values_list("updated_at", flat=True).first()


def unanswered_since(row):
    """When mail the session's model has not answered was first handed to its client; None while it answers."""
    acted = max(filter(None, [
        LLMDelivery.objects.filter(recipient_id=row.id, acknowledged_at__isnull=False)
        .order_by("-acknowledged_at").values_list("acknowledged_at", flat=True).first(),
        LLMMessage.objects.filter(sender_id=row.id).order_by("-created_at")
        .values_list("created_at", flat=True).first()]), default=None)
    oldest = _oldest_unanswered(row, acted)
    if oldest is None:
        return None
    # The session's own assistant turns, by the dialog's host and native session (index: hostname, time).
    from .models import Entry
    turn = (Entry.objects.filter(deleted_at__isnull=True, kind="memory", data__hostname=row.host,
                                 data__session_id=row.native_id, data__role="assistant",
                                 timestamp_created__gt=oldest.timestamp())
            .order_by("-timestamp_created").values_list("timestamp_created", flat=True).first())
    if turn is None:
        return oldest
    return _oldest_unanswered(row, datetime.fromtimestamp(turn, tz=dt_timezone.utc))


def _fresh(row):
    return row.state != "offline" and row.last_seen >= timezone.now() - timedelta(seconds=FRESH_SECONDS)


def _session(row):
    fresh = _fresh(row)
    unanswered = unanswered_since(row) if fresh else None
    return {"id": row.id, "native_id": row.native_id, "name": row.name,
            "host": row.host, "client": row.client, "model": row.model,
            "cwd": row.cwd, "resources": row.resources, "delivery": row.delivery,
            "state": row.state, "last_seen": row.last_seen.isoformat(),
            "online": fresh and unanswered is None,
            "unanswered_since": unanswered.isoformat() if unanswered else None}


def _numbered_instance(base, session_id):
    """The next free numbered instance of a base name: deep -> deep-1, deep-2, …

    A harness that names itself by what it is rather than by where it runs can be started more than
    once, and two live sessions answering to one name would make peer routing ambiguous. The number
    is therefore allocated here, where every live session is visible: the lowest index nobody
    currently online is using. A session that is gone stops holding its number, so a later start
    takes the lowest free one rather than marching upward forever.

    A session that already answers to `<base>-N` keeps that number for as long as it lives, even if a
    lower one frees up: a name that changed under a running session would break every peer that had
    learned it, so the allocation is stable for a session and free only for the next one to start.
    """
    existing = LLMSession.objects.filter(id=session_id).values_list("name", flat=True).first()
    if isinstance(existing, str) and re.match(rf"^{re.escape(base)}-\d+$", existing):
        return existing
    fresh = timezone.now() - timedelta(seconds=FRESH_SECONDS)
    taken = set(
        LLMSession.objects.exclude(id=session_id)
        .exclude(state="offline")
        .filter(last_seen__gte=fresh, name__startswith=f"{base}-")
        .values_list("name", flat=True)
    )
    for index in range(1, 1000):
        candidate = f"{base}-{index}"
        if candidate not in taken:
            return candidate
    return f"{base}-{int(timezone.now().timestamp())}"


def register_session(native_id, name, host, client, model="", cwd="", resources=None, delivery="pull", state="idle", instances=False):
    native_id = _text(native_id, "native_id", 128)
    host = _text(host, "host", 160)
    client = _text(client, "client", 80)
    if state not in SESSION_STATES:
        raise ValueError("state must be idle, active, unknown or offline")
    if delivery not in {"pull", "codex_app_server", "codex_queue", "claude_socket"}:
        raise ValueError("Unsupported delivery capability")
    resources = resources or []
    if not isinstance(resources, list) or len(resources) > 20:
        raise ValueError("resources must be a list of at most 20 names")
    resources = sorted({_text(r, "resource", 160) for r in resources})
    session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["tjai:llm", client, host, native_id])))
    # A name asked for as a base — "deep" — is taken as an intent to be numbered among live peers, so
    # this session registers once as deep-1 or the next free deep-N. A name that already carries an
    # index, or that was derived rather than asked for, is left exactly as given.
    name = _text(name, "name", 160)
    if instances and not _NUMBERED_NAME_RE.match(name):
        name = _numbered_instance(name, session_id)
    row, _ = LLMSession.objects.update_or_create(id=session_id, defaults={
        "native_id": native_id, "name": name, "host": host,
        "client": client, "model": _text(model, "model", 120, False),
        "cwd": _text(cwd, "cwd", 4096, False), "resources": resources,
        "delivery": delivery, "state": state, "last_seen": timezone.now(),
    })
    _forward_stranded(session_id)
    return _session(row)


# Stranded mail older than this is history, not work; a recurring background name
# (a nightly agent) must not inherit last week's backlog.
FORWARD_WINDOW = timedelta(hours=24)


@transaction.atomic
def _forward_stranded(session_id):
    """Move mail a restarted peer never received to the session now bearing its name.

    A delivery is forwarded when it is still `pending` (no client was ever handed
    it), its message was sent while the old session was alive, and it is younger
    than FORWARD_WINDOW. Mail handed to a client may have been read and is not
    repeated; mail sent after the old session died is routed at send time
    (`_current_recipient`). Runs on register and on every heartbeat, so a session
    renamed into the name adopts its mail too.
    """
    row = LLMSession.objects.filter(id=session_id).first()
    if row is None or row.state == "offline":
        return 0
    now = timezone.now()
    stale = (LLMSession.objects.filter(name=row.name, host=row.host).exclude(id=row.id)
             .filter(Q(state="offline") | Q(last_seen__lt=now - timedelta(seconds=FRESH_SECONDS))))
    stranded = (LLMDelivery.objects.select_for_update()
                .exclude(message__sender_id=SCROLL_SENDER)
                .filter(recipient__in=stale, state="pending",
                        message__created_at__lte=F("recipient__last_seen") + timedelta(seconds=FRESH_SECONDS),
                        message__created_at__gte=now - FORWARD_WINDOW))
    held = set(LLMDelivery.objects.filter(recipient_id=row.id).values_list("message_id", flat=True))
    moved = 0
    for delivery in stranded:
        if delivery.message_id in held:
            continue
        delivery.detail = f"forwarded from {delivery.recipient_id}"
        delivery.recipient_id = row.id
        delivery.updated_at = now
        delivery.save(update_fields=["recipient", "detail", "updated_at"])
        held.add(delivery.message_id)
        moved += 1
    if moved:
        _notify(row.id)
    return moved


def heartbeat_session(session_id, state="idle", name=None, model=None, cwd=None):
    if state not in SESSION_STATES:
        raise ValueError("state must be idle, active, unknown or offline")
    changes = {"state": state, "last_seen": timezone.now()}
    for field, value, maximum in [("name", name, 160), ("model", model, 120), ("cwd", cwd, 4096)]:
        if value is not None:
            changes[field] = _text(value, field, maximum, field == "name")
    changed = LLMSession.objects.exclude(id=SCROLL_SENDER).filter(id=_uuid(session_id)).update(**changes)
    if not changed:
        raise ValueError("Unknown session; register first")
    _forward_stranded(_uuid(session_id))
    return {"session_id": session_id, "state": state}


def list_sessions(host=None, resource=None, include_offline=False, limit=100, offset=0):
    _page(limit, offset)
    rows = LLMSession.objects.exclude(id=SCROLL_SENDER).order_by("host", "name", "id")
    if host:
        rows = rows.filter(host=host)
    if resource:
        rows = rows.filter(resources__contains=[resource])
    if not include_offline:
        # Online needs a fresh receiver and a model that answers (unanswered_since); live sessions are few.
        rows = rows.exclude(state="offline").filter(last_seen__gte=timezone.now() - timedelta(seconds=FRESH_SECONDS))
        return [s for s in map(_session, rows) if s["online"]][offset:offset + limit]
    return [_session(row) for row in rows[offset:offset + limit]]


def _channel(session_id):
    return "tjai_comms_" + uuid.UUID(session_id).hex


def _notify(session_id):
    # PostgreSQL emits transactional notifications only after the rows commit.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_notify(%s, '')", [_channel(session_id)])


def _receipt(message):
    return {"message_id": message.id, "sender_id": message.sender_id,
            "sender": message.sender_snapshot, "content": message.content,
            "resource": message.resource, "reply_to": message.reply_to_id,
            "reply_requested": message.reply_requested, "created_at": message.created_at.isoformat(),
            "deliveries": [{"recipient_id": d.recipient_id, "state": d.state,
                            "updated_at": d.updated_at.isoformat(), "detail": d.detail,
                            "acknowledged_at": d.acknowledged_at.isoformat() if d.acknowledged_at else None}
                           for d in message.deliveries.all().order_by("recipient_id")]}


def _current_recipient(recipient_id):
    """The live session now answering to the recipient's name.

    A registration ID lasts one native session, while the name is what peers
    know: a restarted peer comes back under a new ID with the same name, and a
    sender still holding the old ID would otherwise leave its mail pending
    for a session that will never read it (2026-09-24, nine replies to a
    restarted swf-1). An ID that is not online (stale, or its model not
    answering) resolves to the freshest online session with the same name on
    the same host; with none, it stands.
    """
    row = LLMSession.objects.filter(id=recipient_id).first()
    if row is None or (_fresh(row) and unanswered_since(row) is None):
        return recipient_id
    fresh = timezone.now() - timedelta(seconds=FRESH_SECONDS)
    for successor in (LLMSession.objects.filter(name=row.name, host=row.host, last_seen__gte=fresh)
                      .exclude(state="offline").exclude(id=row.id).order_by("-last_seen")):
        if unanswered_since(successor) is None:
            return successor.id
    return recipient_id


@transaction.atomic
def send_message(sender_id, content, message_id, recipient_id=None, resource=None, reply_to=None, reply_requested=False):
    sender_id, message_id = _uuid(sender_id), _uuid(message_id)
    if sender_id == SCROLL_SENDER or (recipient_id and _uuid(recipient_id) == SCROLL_SENDER):
        raise ValueError("The Scroll composer is not a peer session")
    content = _text(content, "content", 16000)
    if bool(recipient_id) == bool(resource):
        raise ValueError("Specify exactly one recipient_id or resource")
    if recipient_id:
        recipient_id = _current_recipient(_uuid(recipient_id))
    resource = _text(resource or "", "resource", 160, False)
    reply_to = _uuid(reply_to) if reply_to else None
    # Serialize duplicate client IDs before checking their immutable envelope.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ["tjai-message:" + message_id])
    existing = LLMMessage.objects.filter(id=message_id).first()
    if existing:
        destinations = list(existing.deliveries.values_list("recipient_id", flat=True))
        if (existing.sender_id != sender_id or existing.content != content
                or existing.resource != resource or existing.reply_to_id != reply_to
                or existing.reply_requested != reply_requested
                or (recipient_id and destinations != [recipient_id])):
            raise ValueError("Message ID already exists with a different envelope")
        return _receipt(existing)
    sender = LLMSession.objects.get(id=sender_id)
    if recipient_id == sender_id:
        raise ValueError("Self-messaging is not supported")
    if recipient_id:
        recipients = [LLMSession.objects.get(id=recipient_id)]
    else:
        recipients = list(LLMSession.objects.filter(resources__contains=[resource],
                          last_seen__gte=timezone.now() - timedelta(seconds=FRESH_SECONDS))
                          .exclude(id=sender_id).exclude(state="offline").order_by("id")[:101])
        if len(recipients) > 100:
            raise ValueError("Resource group exceeds 100 recipients; narrow the destination")
        recipients = [r for r in recipients if unanswered_since(r) is None]
        if not recipients:
            raise ValueError("No online peers are registered for that resource")
    if reply_to and not LLMDelivery.objects.filter(message_id=reply_to, recipient_id=sender_id).exists():
        raise ValueError("A reply must reference a message delivered to the sending session")
    now = timezone.now()
    message = LLMMessage.objects.create(id=message_id, sender=sender, sender_snapshot=_session(sender),
              content=content, resource=resource, reply_to_id=reply_to, reply_requested=reply_requested, created_at=now)
    LLMDelivery.objects.bulk_create([LLMDelivery(message=message, recipient=r, updated_at=now) for r in recipients])
    for recipient in recipients:
        _notify(recipient.id)
    if reply_to:
        acknowledge_message(sender_id, reply_to)
    receipt = _receipt(message)
    # Mail to a session whose model is not answering is kept for it, and the sender is told it waits.
    unanswered = [{"recipient_id": r.id, "name": r.name, "unanswered_since": since.isoformat()}
                  for r in recipients if (since := unanswered_since(r))]
    if unanswered:
        receipt["unanswered"] = unanswered
    return receipt


def _page(limit, offset):
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset must be a nonnegative integer")


def get_messages(session_id, direction="inbox", pending_only=True, limit=50, offset=0):
    session_id = _uuid(session_id)
    _page(limit, offset)
    if not LLMSession.objects.filter(id=session_id).exists():
        raise ValueError("Unknown session")
    if direction == "inbox":
        rows = LLMDelivery.objects.filter(recipient_id=session_id)
        if pending_only:
            rows = rows.filter(acknowledged_at__isnull=True)
        ids = rows.values_list("message_id", flat=True)
        messages = LLMMessage.objects.filter(id__in=ids)
    elif direction == "sent":
        messages = LLMMessage.objects.filter(sender_id=session_id)
        if pending_only:
            messages = messages.filter(deliveries__acknowledged_at__isnull=True).distinct()
    else:
        raise ValueError("direction must be inbox or sent")
    return [_receipt(m) for m in messages.order_by("created_at", "id")[offset:offset + limit]]


@transaction.atomic
def record_delivery(session_id, message_id, state, detail="", claim=False):
    if state not in DELIVERY_STATES - {"pending", "acknowledged"}:
        raise ValueError("Use acknowledge_message for model acknowledgment")
    row = LLMDelivery.objects.select_for_update().get(recipient_id=_uuid(session_id), message_id=_uuid(message_id))
    if claim:
        if state != "uncertain":
            raise ValueError("A dispatch claim must use state uncertain")
        if row.state != "pending":
            return {"claimed": False, "state": row.state, "message_id": row.message_id}
        if row.message.sender_id == SCROLL_SENDER and row.message.created_at + PROMPT_TTL <= timezone.now():
            row.state, row.updated_at, row.detail = "failed", timezone.now(), "Prompt expired before dispatch"
            row.save(update_fields=["state", "detail", "updated_at"])
            return {"claimed": False, "state": row.state, "message_id": row.message_id}
    # An adapter report arriving after a model acknowledgment cannot undo it.
    if row.acknowledged_at is None:
        row.state, row.detail, row.updated_at = state, _text(detail, "detail", 2000, False), timezone.now()
        row.save(update_fields=["state", "detail", "updated_at"])
    result = _receipt(row.message)
    if claim:
        result["claimed"] = True
    return result


@transaction.atomic
def acknowledge_message(session_id, message_id):
    row = LLMDelivery.objects.select_for_update().get(recipient_id=_uuid(session_id), message_id=_uuid(message_id))
    if row.acknowledged_at is None:
        row.state, row.acknowledged_at, row.updated_at = "acknowledged", timezone.now(), timezone.now()
        row.save(update_fields=["state", "acknowledged_at", "updated_at"])
    from .comms_dialog import record_peer_dialog
    record_peer_dialog(row, row.acknowledged_at.timestamp())
    return {"message_id": row.message_id, "recipient_id": row.recipient_id,
            "state": row.state, "acknowledged_at": row.acknowledged_at.isoformat()}


async def wait_messages(session_id, wait_seconds=10, limit=50):
    """Finite async wait for new pending deliveries; no model or web-worker polling."""
    import psycopg
    from psycopg import sql

    session_id = _uuid(session_id)
    if not isinstance(wait_seconds, (int, float)) or not 0 <= wait_seconds <= 25:
        raise ValueError("wait_seconds must be between 0 and 25")
    # Returning to the receiver refreshes its native session state. Existing
    # receivers still ask for 25s. Bound their wait without a client restart.
    wait_seconds = min(wait_seconds, 10)
    _page(limit, 0)
    database = settings.DATABASES["default"]
    params = {p: database.get(k) for p, k in [("dbname", "NAME"), ("user", "USER"),
              ("password", "PASSWORD"), ("host", "HOST"), ("port", "PORT")] if database.get(k)}
    params.update({k: v for k, v in database.get("OPTIONS", {}).items() if k in {"sslmode", "sslrootcert", "sslcert", "sslkey", "service", "options"}})

    def pending():
        # Adapter receive excludes already-handed messages. Unacknowledged
        # messages remain available to the model through get_messages.
        if not LLMSession.objects.filter(id=session_id).exists():
            raise ValueError("Unknown session")
        ids = LLMDelivery.objects.filter(recipient_id=session_id, state="pending").values_list("message_id", flat=True)
        return [_receipt(m) for m in LLMMessage.objects.filter(id__in=ids).order_by("created_at", "id")[:limit]]

    if not wait_seconds:
        return await sync_to_async(pending)()
    async with await psycopg.AsyncConnection.connect(**params, autocommit=True, connect_timeout=5) as listener:
        await listener.execute(sql.SQL("LISTEN {}").format(sql.Identifier(_channel(session_id))))
        # Subscribe before inspecting durable rows to avoid a missed-wake race.
        rows = await sync_to_async(pending)()
        if rows:
            return rows
        async for _ in listener.notifies(timeout=wait_seconds, stop_after=1):
            break
        return await sync_to_async(pending)()
