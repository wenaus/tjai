"""Personal dialog source for the TeamComms scroll. Reads only the TJAI database."""
from functools import lru_cache
import secrets
import json
import time

from django.contrib.auth.decorators import login_required
from django.contrib.postgres.search import SearchQuery
from django.db.models import Count, Max, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe, require_http_methods
from django.views.decorators.csrf import csrf_protect

from teamcomms.ui import scroll
from . import scroll_prompts, scroll_topics
from .scroll_boards import BOARDS, TC_URL, board_filter, board_links, board_turn, board_versions, comment_counts
from .scroll_seen import highlight
from .comms_dialog import client_spellings
from .comms_models import LLMSession
from .dialog import BROWSER_REPORTS, MEMORY_JOB_PREFIX, dialog_text
from .dialog_context import TEAMCOMMS_DIALOG_CONTEXT
from .dialog_people import dialog_attribution, dialog_population, sync_state
from .models import Entry
from .services import fts_normalize
from .teamcomms_dialog import person


TEAMCOMMS = '_teamcomms'
# Known unattended launchers predate the session:agent resource marker.
AGENT_SESSIONS = {'swf-watch', 'epicprod-nightly', 'epicprod-alarms', 'prod-notify'}
# The automatic enrollment notice in teamcomms.connectors.receiver. A normal
# greeting, a quoted notice or a message about AI Hi stays in the conversation.
AI_HI = Q(context_id=TEAMCOMMS_DIALOG_CONTEXT, data__dialog_projection='teamcomms',
          data__author_identity__participant_kind='ai', content__startswith='AI Hi — ',
          content__endswith='Coordinating through TeamComms; no reply needed.')


@login_required
@never_cache
@require_safe
def page(request):
    nonce = secrets.token_urlsafe(24)
    context = {'current_page': 'scroll', 'menu_nonce': nonce,
               'topic_write': reverse('scroll_topics') if request.user.is_superuser else '',
               'board_write': reverse('scroll_board'), 'team_board': 'https://epic-devcloud.org/dev/teamcomms/entries?board=tc&review=1'}
    response = HttpResponse(scroll.page(
        feed=reverse('scroll_feed'), assets=reverse('scroll') + 'assets',
        clients='https://epic-devcloud.org/prod/teamcomms/clients' if request.user.is_superuser else None,
        title='TJAI', head_html=render_to_string('tjai_app/_scroll_head.html', context, request=request),
        navigation_html=render_to_string('tjai_app/_menu.html', context, request=request)))
    response['Referrer-Policy'] = 'same-origin'
    response['Content-Security-Policy'] = (
        f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'nonce-{nonce}'; "
        "style-src-attr 'unsafe-inline'; object-src 'none'; base-uri 'none'")
    return response


@login_required
@require_safe
def asset(request, name):
    if name not in ('scroll.js', 'scroll.css', 'topics.js', 'timeline.js', 'composer.js',
                    'board-editor.css', 'board-editor.js', 'board-history.js', 'board-labels.js', 'board-comments.js', 'editor.js'):
        raise Http404
    return FileResponse((scroll.ROOT / 'assets' / name).open('rb'),
                        headers={'Cache-Control': 'private, no-cache'})


@lru_cache(maxsize=1)
def _sessions(minute):
    # Reusing a session name after a restart keeps the conversation together.
    by_key, by_name, agents = {}, {}, set()
    for native, host, client, name, resources in LLMSession.objects.order_by('-last_seen').values_list(
            'native_id', 'host', 'client', 'name', 'resources'):
        if native and name:
            if 'session:agent' in resources or (host == 'swf-testbed' and name in AGENT_SESSIONS):
                agents.add(name)
            for spelling in client_spellings(client):
                by_key.setdefault((native, host, spelling), name)
            by_name.setdefault(name, []).append(native)
    return by_key, by_name, agents


def _weekly_people(newest, local, state, fresh):
    """Connection history determines membership. Authored turns only supply links."""
    cutoff = time.time() - 7 * 86400
    people = {r['id']: dict(name='Torre' if r['id'] == local else r['name'],
                            latest=r['latest'], online=r['count'] if fresh else 0)
              for r in state.get('weekly_people', []) if r['latest'] >= cutoff}
    if not people:
        return []
    recent = newest.filter(context_id=TEAMCOMMS_DIALOG_CONTEXT, timestamp_created__gte=cutoff)
    for author, stamp, turn in recent.values_list('data__author_identity', 'timestamp_created', 'pk'):
        if author:
            row = people.get(person(author)[0])
            if row is not None and 'turn' not in row:
                row.update(turn=turn, contributed=stamp)
    return sorted(people.values(), key=lambda p: (not p['online'], -p['latest']))


def dialog_rows():
    # Exclude report-only turns before paging, counting or calculating recency.
    return dialog_population(Entry.objects.filter(deleted_at__isnull=True)).filter(
        Q(data__content_type__isnull=True) | ~Q(data__content_type='thinking')).exclude(
        context_id=scroll_topics.CURRENT_DIALOG_CONTEXT, data__role='assistant',
        content__regex=BROWSER_REPORTS + '$')


def _memory_jobs():
    # Native IDs only. A restarted interactive session may reuse a job's name.
    jobs = dialog_rows().filter(data__client='codex', data__role='harness',
        search_vector=SearchQuery('memory writing agent', config='english'),
        content__startswith=MEMORY_JOB_PREFIX).values_list('data__session_id', flat=True)
    return tuple(sid for sid in jobs if sid)


def _feed(params, user_id=None, *, personal_admin=False):
    opened = time.time()
    selected, q = scroll.filters(params)
    base = dialog_rows()
    # Leave earlier links and paging cursors usable even if they name a greeting.
    cursor = params.get('turn') or params.get('before') or params.get('after')
    minute = int(time.monotonic() // 60)
    memory_jobs = set(_memory_jobs())
    background = Q(data__session_id__isnull=False, data__session_id__in=memory_jobs)
    generated = background
    if params.get('turn') and base.filter(generated, pk=params['turn']).exists():
        generated = Q(pk__in=[])
    hidden = AI_HI | generated
    rows = base.exclude(hidden & ~Q(pk=cursor) if cursor else hidden).only(
        'id', 'context_id', 'data', 'content', 'timestamp_created', 'timestamp_modified')
    targets = [s for s in scroll_prompts.targets() if s['native_id'] not in memory_jobs] if personal_admin else []
    names, groups, agents = _sessions(minute)
    if any(names.get((s['native_id'], s['host'], s['client'])) != s['name'] for s in targets):
        # A receiver can join or change its name between minute ticks.
        _sessions.cache_clear()
        names, groups, agents = _sessions(minute)

    def session_filter(keys):
        # The imported messages and shared transcript turns occupy their own
        # context. A sender's native session ID is neither required nor unique.
        ids = {native for key in keys if key != TEAMCOMMS for native in groups.get(key, [key])}
        match = Q(data__session_id__in=list(ids))
        if '_other' in keys:
            match |= Q(data__session_id='') | Q(data__session_id=None) | Q(data__session_id__isnull=True)
        match &= ~Q(context_id=TEAMCOMMS_DIALOG_CONTEXT)
        if TEAMCOMMS in keys:
            match |= Q(context_id=TEAMCOMMS_DIALOG_CONTEXT)
        return match

    streams = [key for key in selected if key not in BOARDS]
    boards = [key for key in selected if key in BOARDS]
    if streams:
        rows = rows.filter(session_filter(streams))
    # Scope the topic list to whole sessions, before search, topic and paging.
    topic_rows = rows if streams else (base.none() if boards else None)
    additional = None
    subject = params.get('topic')
    participants = None
    if subject:
        if not personal_admin or boards:
            raise ValueError('Unavailable topic')
        subject = scroll_topics.lookup(subject)
        # Determine participation before narrowing by session, search or page.
        participants = scroll_topics.participants(subject, params)
        if params.get('interval'):
            rows = scroll_topics.selected_rows(rows, subject, params['interval'])
        else:
            rows = rows.filter(pk__in=participants.values('pk'))
    elif boards or (q and not selected):
        notes = Entry.objects.filter(board_filter(boards or BOARDS, user_id)).only(
            'id', 'context_id', 'data', 'content', 'timestamp_created', 'timestamp_modified')
        if streams or not selected:
            additional = notes
        else:
            rows = notes
    if q:
        match = Q(search_vector=SearchQuery(fts_normalize(q), search_type='websearch', config='english'))
        if 'days' not in params and 'hours' in params:
            lo, hi = scroll_topics.timeline_bounds(params)
            match &= Q(timestamp_created__gte=lo, timestamp_created__lt=hi)
        elif since := scroll.search_since(params):
            match &= Q(timestamp_created__gte=since.timestamp())
        rows = rows.filter(match)
        if additional is not None:
            additional = additional.filter(match)
    tag = params.get('tag')
    if tag and (not personal_admin or boards):
        raise ValueError('Unavailable tag')
    if personal_admin and not boards:
        from .scroll_tags import counts, tagged
        scope = rows
        bounds = scroll_topics.timeline_bounds(params) if 'hours' in params else scroll.time_bounds(params)
        if bounds:
            scope = scope.filter(timestamp_created__gte=bounds[0], timestamp_created__lt=bounds[1])
        tag_counts = counts(scope)
        if tag:
            rows = tagged(scope, tag)
            additional = None
    sync = None
    if personal_admin and not boards and params.get('visible') and additional is None and not q:
        # Compare the actual displayed slice on every poll. Late inserts and
        # modifications retain their source time, even with a delayed commit.
        known = json.loads(params['visible'])
        if not isinstance(known, dict) or not known:
            raise ValueError('Invalid visible turns')
        start, end = float(params.get('low', 0)), float(params['high'])
        if fixed := scroll.time_bounds(params):
            rows = rows.filter(timestamp_created__gte=fixed[0], timestamp_created__lt=fixed[1])
        visible = rows.filter(timestamp_created__range=(start, end))
        revisions = dict(visible.values_list('pk', 'timestamp_modified'))
        diff = [pk for pk, revision in revisions.items() if known.get(pk) != revision]
        batch = list(visible.filter(pk__in=diff[:scroll.PAGE_SIZE]).order_by('timestamp_created', 'pk'))
        later = list(rows.filter(timestamp_created__gt=end).order_by('timestamp_created','pk')[:scroll.PAGE_SIZE+1])
        batch.extend(later[:scroll.PAGE_SIZE])
        before = rows.filter(timestamp_created__lt=start).exists()
        after = len(later) > scroll.PAGE_SIZE
        sync = dict(drop=list(known.keys() - revisions.keys()), more=len(diff) > scroll.PAGE_SIZE)
        if before and params.get('opened'):
            # A recovery older than the loaded page should be reachable without
            # silently inserting a disconnected island into the paging cursors.
            older = rows.filter(timestamp_created__lt=start,
                                timestamp_modified__gte=float(params['opened']))
            sync['earlier'] = list(older.order_by('timestamp_created','pk').values_list(
                'pk', 'timestamp_created'))
        # New curation never rewrites the source turn's modification time.
        pins = [dict(id=k, topicEligible=True) for k in revisions]
        from .scroll_tags import decorate as tags_for
        tags_for(pins)
        sync['tags'] = {p['id']:p['tags'] for p in pins if p.get('tags')}
    else:
        batch, before, after = scroll.window(rows, params, timestamp='timestamp_created', additional=additional)
    choices = {}

    def identify(native, host, client, context):
        if context == TEAMCOMMS_DIALOG_CONTEXT:
            choices.setdefault(TEAMCOMMS, {'name': 'TeamComms', 'kind': 'teamcomms'})
            return TEAMCOMMS
        name = names.get((native, host, client))
        key = name or native or '_other'
        label = name or (f"{client or 'Session'} {native[:6]}" if native else 'Other')
        choices.setdefault(key, {'name': label, 'host': host or ''})
        if name in agents:
            choices[key]['kind'] = 'agent'
        return key

    # Every live poll carries activity for other sessions too. Heartbeats do
    # not count, and reading history must never reset the last turn time.
    # Harness and system records may be replayed in history, but cannot make
    # a session appear or advance its activity clock. Direct links that reveal
    # a background job must not promote it into the picker either.
    newest = base.exclude(AI_HI | background).filter(
        Q(data__role__in=['user', 'assistant', 'peer', 'human']) |
        Q(context_id=TEAMCOMMS_DIALOG_CONTEXT)).exclude(content='').order_by('-timestamp_created', '-id')
    identity = ('data__session_id', 'data__hostname', 'data__client', 'context_id')
    # Apply content filters across sessions, before narrowing to the selected
    # stream. Other matching sessions remain available for a quick switch.
    matching = participants
    window = scroll.time_bounds(params)
    if personal_admin and not boards and (q or tag or window):
        if matching is None:
            matching = newest
        if q:
            matching = matching.filter(match)
        if tag:
            matching = tagged(matching, tag)
            window = bounds
        if window:
            matching = matching.filter(timestamp_created__gte=window[0], timestamp_created__lt=window[1])
    if matching is not None:
        activity = matching.order_by().values_list(*identity).annotate(latest=Max('timestamp_created'))
    else:
        start, end = scroll_topics.timeline_bounds(params)
        activity = newest.filter(timestamp_created__gte=start, timestamp_created__lt=end).order_by(
            ).values_list(*identity).annotate(latest=Max('timestamp_created'))
    for native, host, client, context, stamp in activity:
        info = choices[identify(native, host, client, context)]
        info['latest'] = max(stamp, info.get('latest', 0))
    state = sync_state()
    local = state.get('local_person_id')
    # The connector belongs to the personal site's operator, never to guest logins.
    access = state.get('board_access') or {}
    if not personal_admin or access.get('id') != local or access.get('at', 0) < time.time() - 300:
        access = {}
    turns = []
    versions = board_versions(batch)
    for row in batch:
        data = row.data or {}
        if data.get('scroll_board') in BOARDS:
            turns.append(board_turn(row, user_id, access, versions))
            continue
        who = dialog_attribution(data, local)
        speaker = who['speaker'].removesuffix(' · human').removesuffix(' · AI')
        if who['source'] == 'Dialog' and data.get('role') == 'assistant':
            # Model and effort can change within one session.
            client = {'codex': 'Codex', 'claude-code': 'Claude', 'claude': 'Claude'}.get(speaker, speaker)
            speaker = data.get('model') or client
            if data.get('reasoning_effort'):
                speaker = f"{speaker} · {data['reasoning_effort']}"
        sid = identify(data.get('session_id'), data.get('hostname'), data.get('client'), row.context_id)
        ref = data.get('entry_id') or row.pk
        author = data.get('author_identity') or data.get('peer_sender') or {}
        ai_peer = data.get('role') == 'peer' and (
            who['source'] == 'TJAI' or (author.get('participant_kind') or author.get('kind')) == 'ai')
        details = {}
        if sid == TEAMCOMMS:
            details = dict(audience=who.get('audience', ''), topic=data.get('topic', ''),
                           source=who['source'])
        if personal_admin and row.context_id == scroll_topics.CURRENT_DIALOG_CONTEXT:
            details['topicEligible'] = data.get('role') in ('user', 'assistant') and sid not in agents
        text = row.content
        if row.context_id == scroll_topics.CURRENT_DIALOG_CONTEXT:
            text = dialog_text(data.get('role'), text)
        turns.append(dict(id=row.pk, time=row.timestamp_created, modified=row.timestamp_modified, session=sid, **details,
                          ai_peer=ai_peer,
                          scroll_links=data.get('scroll_links') or {},
                          role=data.get('role'), phase=data.get('phase'), client=data.get('client'),
                          speaker=speaker, text=text,
                          href=reverse('entry_detail', args=[ref])))
    # Keep TeamComms reachable even when the recent window is all personal dialog.
    extra = set(choices).union(streams, [TEAMCOMMS]) if matching is None else set()
    # All live destinations
    # belong in the overview, even before their first prompt. Only an actual
    # turn supplies an age. A topic still shows just its participants.
    live = set()
    if matching is None:
        for s in targets:
            live.add(identify(s['native_id'], s['host'], s['client'], scroll_topics.CURRENT_DIALOG_CONTEXT))
        extra.update(live)
    for key in extra:
        if 'latest' in choices.get(key, {}):
            continue
        last = newest.filter(session_filter([key])).values_list(
            'data__session_id', 'data__hostname', 'data__client', 'context_id', 'timestamp_created').first()
        if last:
            choices[identify(*last[:4])]['latest'] = last[4]
    # TeamComms marks a receiver stale after 90 seconds. A failed importer
    # must not keep old green indicators or picker destinations alive.
    fresh = state.get('presence_at', 0) >= opened - 90
    people = (_weekly_people(newest, local, state, fresh)
              if personal_admin and state.get('source') == TC_URL else [])
    if people and matching is None:
        live.add(identify(None, None, None, TEAMCOMMS_DIALOG_CONTEXT))
    # Metadata for a loaded card is not evidence of a selectable session.
    session_choices = sorted(key for key, info in choices.items() if 'latest' in info or key in live)
    if TEAMCOMMS in choices:
        choices[TEAMCOMMS]['people'] = people
    for key, label in BOARDS.items():
        stats = Entry.objects.filter(board_filter([key], user_id)).aggregate(
            count=Count('pk'), latest=Max('timestamp_modified'), lastEntry=Max('timestamp_created'))
        stats['latest'] = stats['latest'] or 0
        choices[key] = dict(name=label, kind='board', **stats)
    if user_id is not None:
        board_links(turns, user_id)
        comment_counts(turns)
        highlight(user_id, choices, turns)
    result = dict(turns=scroll.render_turns(turns, params), sessions=choices, sessionChoices=session_choices,
                  before=before, after=after)
    if personal_admin:
        result['opened'] = opened
        if sync is not None:
            result['sync'] = sync
        result['promptTargets'] = targets
        if local and state.get('source') == TC_URL:
            result['teamTargets'] = {'owner': local, 'people': state.get('online_people') if fresh else None}
        if user_id is not None:
            result['queuedPrompts'] = scroll_prompts.queued(user_id)
        if params.get('receipt') and user_id is not None:
            result['promptReceipt'] = scroll_prompts.lookup(params['receipt'], user_id)
        from .scroll_tags import decorate
        decorate(turns)
        if not boards:
            result['tagCounts'] = tag_counts
        result['topics'] = scroll_topics.describe(turns, subject, topic_rows, params, participants)
        if tag:
            result['total'] = next((t['count'] for t in tag_counts if t['tag'] == tag), 0)
        elif subject and not q:
            result['total'] = result['topics']['stats']['count']
        elif not params.get('before') and not params.get('after') and sync is None:
            # Count bounded views once at entry, never scan all history on a poll.
            if not before and not after:
                result['total'] = len(turns)
            elif bounds := scroll.time_bounds(params):
                window = dict(timestamp_created__gte=bounds[0], timestamp_created__lt=bounds[1])
                result['total'] = rows.filter(**window).count()
                if additional is not None:
                    result['total'] += additional.filter(**window).count()
    return result


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def feed(request):
    try:
        params = request.POST if request.method == 'POST' else request.GET
        return JsonResponse(_feed(params, request.user.pk, personal_admin=request.user.is_superuser))
    except (ValueError, TypeError, KeyError):
        return JsonResponse({'error': 'Invalid selection or turn unavailable'}, status=400)
