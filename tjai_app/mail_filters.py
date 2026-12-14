"""Mail filters: a defined Gmail search whose new matches are messaged to subscribed sessions.

See docs/mail-filters.md. The TJAI Gmail add-on runs each enabled filter's
query on a timer and reports the matching messages here. This module decides
which messages are new for each subscriber, sends the subscriber's online
session one TJAI peer message about them, and records the run. A run with
nothing new sends nothing. Mail is read only by the add-on, read-only; no
message body is stored.

The decision (`plan`) is a pure function; the database, messaging and Capcom
calls are confined to `report`, `filters` and `check_stale`.
"""
import html
import json
import logging
import time
import uuid
from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

from .db_log_handler import DbLogHandler

# Every run's outcome is an AppLog row (source mail-filter); the tjai_app
# logger keeps only warnings, so this logger has its own handler.
logger = logging.getLogger('mail_filter')
if not logger.handlers:
    logger.addHandler(DbLogHandler(source='mail-filter'))
    logger.setLevel(logging.INFO)

FILTERS_KEY = 'mail_filters'
STALE_SECONDS = 45 * 60  # three missed 15-minute runs
NOTICE_SOURCE = 'tjai-system'
SYSTEM_URL = 'https://etaverse.com/tjai/system/'
SENDER = {'native_id': 'tjai-mail-filter', 'name': 'mail-filter', 'host': 'ec2dev', 'client': 'tjai'}
MESSAGE_LIMIT = 16000  # comms.send_message's content bound
ET = ZoneInfo('America/New_York')


# ── Definitions ─────────────────────────────────────────────────────────

def parse_filters(text):
    """The filter definitions held in sysconfig `mail_filters`, validated.

    Each is {name, query, subscribers: [{name, host}], enabled, instructions?}.
    Raises ValueError naming the first fault.
    """
    if not text:
        return []
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f'{FILTERS_KEY} is not valid JSON: {e}')
    if not isinstance(raw, list):
        raise ValueError(f'{FILTERS_KEY} must be a list of filters')
    out, names = [], set()
    for f in raw:
        if not isinstance(f, dict):
            raise ValueError('each filter must be an object')
        name, query = str(f.get('name') or '').strip(), str(f.get('query') or '').strip()
        if not name or not query:
            raise ValueError('each filter needs a name and a query')
        if name in names:
            raise ValueError(f'filter {name} is defined twice')
        names.add(name)
        subs = f.get('subscribers') or []
        if not isinstance(subs, list) or not all(
                isinstance(s, dict) and s.get('name') and s.get('host') for s in subs):
            raise ValueError(f'filter {name}: subscribers must be [{{name, host}}, ...]')
        out.append({'name': name, 'query': query, 'enabled': bool(f.get('enabled', True)),
                    'instructions': str(f.get('instructions') or '').strip(),
                    'subscribers': [{'name': str(s['name']), 'host': str(s['host'])} for s in subs]})
    return out


def subscriber_key(sub):
    return f"{sub['name']}@{sub['host']}"


def state_key(name):
    return f'mail_filter_{name}_state'


# ── Decision ────────────────────────────────────────────────────────────

def plan(filter_def, state, messages, online):
    """What one report does, without side effects.

    filter_def: a parsed filter. state: its stored state ({} before the first
    report). messages: the matching messages, each with an `id`. online: the
    online session id for each subscriber key, or None.

    A subscriber's first report is its baseline: every current match is
    recorded as reported and nothing is sent. Afterwards a match not yet
    reported to a subscriber is sent once that subscriber is online, and only
    then recorded. Reported ids that no longer match are dropped, so the
    record holds the current matches only.

    Returns {'sends': {key: [messages]}, 'waiting': {key: count},
    'baseline': [keys], 'reported': {key: [ids]}}; `reported` is the record
    to store once the sends succeed.
    """
    current = list({m['id']: m for m in messages if m.get('id')}.values())
    current_ids = {m['id'] for m in current}
    before = state.get('reported') or {}
    sends, waiting, baseline, reported = {}, {}, [], {}
    for sub in filter_def['subscribers']:
        key = subscriber_key(sub)
        if key not in before:
            baseline.append(key)
            reported[key] = sorted(current_ids)
            continue
        kept = [i for i in before[key] if i in current_ids]
        seen = set(kept)
        new = [m for m in current if m['id'] not in seen]
        if new and online.get(key):
            sends[key] = sorted(new, key=lambda m: m.get('date_ms') or 0)
            kept = kept + [m['id'] for m in new]
        elif new:
            waiting[key] = len(new)
        reported[key] = sorted(kept)
    return {'sends': sends, 'waiting': waiting, 'baseline': baseline, 'reported': reported}


def _when(date_ms):
    if not date_ms:
        return 'date unknown'
    t = datetime.fromtimestamp(int(date_ms) / 1000, tz=dt_timezone.utc).astimezone(ET)
    return t.strftime('%m/%d %H:%M ET')


def message_texts(filter_def, messages):
    """The notice for a subscriber, split into as many messages as the size bound needs."""
    def head(n):
        text = (f"mail-filter {filter_def['name']}: {n} new message(s) matching "
                f"`{filter_def['query']}`.")
        return text + (' ' + filter_def['instructions'] if filter_def['instructions'] else '')

    items = []
    for m in messages:
        snippet = html.unescape(m.get('snippet') or '').strip()
        items.append('\n'.join(filter(None, [
            f"- {_when(m.get('date_ms'))}, {m.get('from') or 'unknown sender'}: "
            f"{m.get('subject') or '(no subject)'}",
            f'  {snippet}' if snippet else '',
            f"  {m['link']}" if m.get('link') else ''])))
    texts, batch = [], []
    for item in items:
        candidate = batch + [item]
        if batch and len(head(len(candidate))) + sum(len(i) + 1 for i in candidate) > MESSAGE_LIMIT:
            texts.append(batch)
            batch = [item]
        else:
            batch = candidate
    if batch:
        texts.append(batch)
    return ['\n'.join([head(len(b))] + b) for b in texts]


# ── Server side ─────────────────────────────────────────────────────────

def _load_filters():
    from .models import SysConfig
    row = SysConfig.objects.filter(key=FILTERS_KEY).first()
    return parse_filters(row.value if row else '')


def filters():
    """The enabled filters' names and queries, for the add-on."""
    return [{'name': f['name'], 'query': f['query']} for f in _load_filters() if f['enabled']]


def _online_sessions(filter_def):
    from . import comms
    online = {}
    for sub in filter_def['subscribers']:
        rows = [s for s in comms.list_sessions(host=sub['host']) if s['name'] == sub['name']]
        rows.sort(key=lambda s: s['last_seen'], reverse=True)
        online[subscriber_key(sub)] = rows[0]['id'] if rows else None
    return online


def _sender_id():
    from . import comms
    return comms.register_session(SENDER['native_id'], SENDER['name'], SENDER['host'],
                                  SENDER['client'], delivery='pull')['id']


def _notice(name, title, severity, detail=''):
    """One Capcom row per filter: a problem, its change, and its recovery thread onto it."""
    from .capcom import emit_notice
    emit_notice(NOTICE_SOURCE, title, severity=severity, url=SYSTEM_URL,
                dedup_key=f'mail-filter-{name}', data={'detail': detail} if detail else None)


def _set_problem(state, name, problem, title, detail=''):
    """Record a problem; notify Capcom only when it starts or changes, so a
    lasting fault is one unread notice rather than one every run."""
    if (state.get('problem'), state.get('last_error', '')) != (problem, detail):
        _notice(name, title, 'warning', detail)
    state['problem'] = problem


def _log(name, outcome, detail, level=logging.INFO):
    logger.log(level, 'mail filter %s: %s%s', name, outcome, f' ({detail})' if detail else '',
               extra={'event': 'mail_filter_run', 'run_status': outcome})


def report(name, ok, messages, error=''):
    """Record one run of filter `name` and message the subscribers what is new.

    Returns {'outcome', 'sent', 'waiting', 'baseline'}. Outcomes: `failed`
    (the add-on's query failed), `baseline`, `checked` (nothing new),
    `delivered` (something sent), `waiting` (new, subscriber offline).
    """
    from django.db import transaction
    from . import comms
    from .models import SysConfig

    defs = {f['name']: f for f in _load_filters()}
    if name not in defs:
        raise ValueError(f'no mail filter named {name}')
    filter_def = defs[name]
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError('messages must be a list of objects')
    now = time.time()
    with transaction.atomic():
        row, _ = SysConfig.objects.select_for_update().get_or_create(
            key=state_key(name), defaults={'value': '{}', 'timestamp_modified': now})
        try:
            state = json.loads(row.value or '{}')
        except json.JSONDecodeError as e:
            raise ValueError(f'{state_key(name)} is not valid JSON: {e}')
        was_failing = bool(state.get('problem'))
        state['last_run'] = now
        if not ok:
            error = str(error) or 'the add-on reported a failure without a message'
            _set_problem(state, name, 'failed', f'Mail filter {name} failed', error)
            state.update(last_outcome='failed', last_error=error)
            row.value, row.timestamp_modified = json.dumps(state), now
            row.save(update_fields=['value', 'timestamp_modified'])
            _log(name, 'failed', error, logging.WARNING)
            return {'outcome': 'failed', 'sent': 0, 'waiting': 0, 'baseline': []}

        recipients = _online_sessions(filter_def)
        result = plan(filter_def, state, messages, recipients)
        sender = _sender_id() if result['sends'] else None
        sent = 0
        for key, msgs in result['sends'].items():
            for i, text in enumerate(message_texts(filter_def, msgs)):
                message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(
                    ['tjai:mail-filter', name, recipients[key], sorted(m['id'] for m in msgs), i])))
                comms.send_message(sender, text, message_id, recipient_id=recipients[key])
            sent += len(msgs)
        outcome = ('delivered' if sent else 'waiting' if result['waiting']
                   else 'baseline' if result['baseline'] else 'checked')
        state.update(reported=result['reported'], last_outcome=outcome, last_ok=now,
                     last_error='', problem='')
        if result['waiting']:
            state['waiting'] = result['waiting']
        else:
            state.pop('waiting', None)
        row.value, row.timestamp_modified = json.dumps(state), now
        row.save(update_fields=['value', 'timestamp_modified'])
    detail = ', '.join(filter(None, [
        f'{sent} sent' if sent else '',
        f"{sum(result['waiting'].values())} waiting for an offline subscriber" if result['waiting'] else '',
        f"baseline for {', '.join(result['baseline'])}" if result['baseline'] else '']))
    _log(name, outcome, detail)
    if was_failing:
        _notice(name, f'Mail filter {name} running again', 'info')
    return {'outcome': outcome, 'sent': sent, 'waiting': sum(result['waiting'].values()),
            'baseline': result['baseline']}


def check_stale(now=None):
    """Warn in Capcom for each enabled filter with no report in STALE_SECONDS.

    Run by scripts/mail_filter_watch.py on a schedule. Returns the names warned.
    """
    from django.db import transaction
    from .models import SysConfig
    now = now or time.time()
    warned = []
    for f in _load_filters():
        if not f['enabled']:
            continue
        with transaction.atomic():
            row, _ = SysConfig.objects.select_for_update().get_or_create(
                key=state_key(f['name']), defaults={'value': '{}', 'timestamp_modified': now})
            state = json.loads(row.value or '{}')
            last = state.get('last_run')
            if last and now - last <= STALE_SECONDS:
                continue
            since = (datetime.fromtimestamp(last, tz=dt_timezone.utc).astimezone(ET)
                     .strftime('%m/%d %H:%M ET') if last else None)
            title = (f"Mail filter {f['name']} has not run since {since}" if since
                     else f"Mail filter {f['name']} has never run")
            if state.get('problem') != 'stale':
                _log(f['name'], 'stale', title, logging.WARNING)
            _set_problem(state, f['name'], 'stale', title, state.get('last_error', ''))
            row.value, row.timestamp_modified = json.dumps(state), now
            row.save(update_fields=['value', 'timestamp_modified'])
        warned.append(f['name'])
    return warned
