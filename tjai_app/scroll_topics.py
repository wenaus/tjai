"""Topic index for the operator's personal dialog. No writes to entries or TeamComms."""
from collections import defaultdict
import json
import time

from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.db.models import Count, F, Max, Q
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from teamcomms.ui import topics
from teamcomms.ui.scroll import time_bounds
from .comms_dialog import client_family
from .dialog import dialog_text
from .dialog_context import CURRENT_DIALOG_CONTEXT
from .dialog_people import dialog_attribution
from .models import DialogAssociation as Association, DialogTopic as Topic, SysConfig


def sources(*, boundaries=False):
    from .scroll import dialog_rows, _memory_jobs, _sessions
    minute = int(time.monotonic() // 60)
    _, groups, agents = _sessions(minute)
    ignored = set(_memory_jobs())
    for agent in agents:
        ignored.update(groups.get(agent, []))
    roles = ['user', 'assistant', 'peer'] if boundaries else ['user', 'assistant']
    return dialog_rows().filter(context_id=CURRENT_DIALOG_CONTEXT, data__role__in=roles).exclude(data__session_id__in=list(ignored))


def lock():
    # Serialize short edits and the scheduled pass even on an empty index.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(17399, 37)")


def visible():
    return Association.objects.exclude(accepted=False).filter(topic__discarded=False)


def highlights(matches):
    return matches.filter(Q(accepted=True) | Q(intervals__isnull=False)).distinct()


def family(matches, topic):
    """Read through one level, keeping the actual assignments on their topics."""
    if topic.parent_id:
        return matches.filter(topic=topic)
    return matches.filter(Q(topic=topic) | Q(topic__parent=topic))


def selected_rows(rows, topic, interval=None):
    matches = family(visible(), topic)
    if interval:
        marked = matches.filter(turn=interval, intervals__isnull=False).values('intervals')
        if marked.exists():
            matches = matches.filter(intervals__in=marked)
        # Historical links from the former automatic plot still open in topic history.
    return rows.filter(pk__in=matches.values('turn'))


def timeline_bounds(params):
    hours = int(params.get('hours', 24))
    if hours not in {1, 3, 6, 12, 24, 48, 72, 168, 336, 720}:
        raise ValueError('Unknown timeline range')
    now = (int(time.time()) // 60 + 1) * 60
    end = min(now, max(0, int(params.get('until') or now)))
    return time_bounds(params) or (end - hours * 3600, end)


def participants(topic, params):
    """Include an ongoing conversation without writing speculative topic links."""
    if 'hours' not in params:
        return selected_rows(sources(), topic)
    start, end = timeline_bounds(params)
    window = dict(timestamp_created__gte=start, timestamp_created__lt=end)
    dialog = sources(boundaries=True).filter(**window)
    rows = dialog.exclude(data__role='peer')
    links = family(visible(), topic)
    reviewed = highlights(links)
    # Browse topics also offers unreviewed candidates. Once a topic has
    # reviewed dialog, a keyword alone cannot establish participation.
    if not reviewed.exists():
        return rows.filter(pk__in=links.values('turn'))
    # Paging, session choices and stats each use this set. Resolve it once
    # rather than repeating the interval and reference joins for each query.
    selected = set(reviewed.filter(stamp__gte=start, stamp__lt=end).values_list('turn', flat=True))
    confirmed = selected.union(links.filter(stamp__gte=start, stamp__lt=end,
        topic__products__turn=F('turn')).values_list('turn', flat=True))
    if not selected or params.get('interval') or (params.get('until') and params.get('live') != '1'):
        return rows.filter(pk__in=confirmed)

    # Look at the last reviewed subject in each native conversation, never
    # across restarts sharing a display name. A new review supersedes the
    # provisional continuation. Skip assistant work triggered by a peer.
    identity = ('data__hostname', 'data__session_id', 'data__client')
    latest = rows.filter(pk__in=selected).order_by(*identity, '-timestamp_created', '-pk').distinct(*identity)
    anchors = list(latest.values_list('data__session_id', 'timestamp_created'))
    if not anchors:
        return rows.filter(pk__in=confirmed)
    since = min(stamp for _, stamp in anchors)
    recent = dialog.filter(timestamp_created__gte=since, data__session_id__in=[s for s, _ in anchors])
    marked = set(highlights(visible()).filter(stamp__gte=since, stamp__lt=end)
                 .values_list('turn', flat=True))
    pending, peers = {}, set()
    fields = ('pk', *identity, 'data__role')
    for pk, host, session, client, role in recent.order_by('timestamp_created', 'pk').values_list(*fields):
        if not session:
            continue
        key = (host, session, client_family(client))
        if role == 'peer':
            peers.add(key)
        elif pk in marked:
            peers.discard(key)
            if pk in selected:
                pending[key] = []
            else:
                pending.pop(key, None)
        elif key in pending:
            if role == 'user':
                peers.discard(key)
            if key not in peers:
                pending[key].append(pk)
    continuation = [pk for turns in pending.values() for pk in turns]
    if continuation:
        rejected = Association.objects.filter(accepted=False, topic__discarded=False, turn__in=continuation)
        excluded = family(rejected, topic).values_list('turn', flat=True)
        confirmed.update(set(continuation).difference(excluded))
    return rows.filter(pk__in=confirmed)


def activity(matches, params):
    start, end = timeline_bounds(params)
    rows = sources().filter(timestamp_created__gte=start, timestamp_created__lt=end)
    events = matches.filter(stamp__gte=start, stamp__lt=end, turn__in=rows.values('pk'))
    from .dialog_artifacts import timeline_products
    from .dialog_intervals import timeline
    refs = list(timeline_products(events))
    material = set()
    if refs:
        from .scroll import _sessions
        names = _sessions(int(time.monotonic() // 60))[0]
        fields = ('pk', 'data__session_id', 'data__hostname', 'data__client')
        sessions = {pk: names.get((sid, host, client)) or host or client or ''
                    for pk, sid, host, client in rows.filter(pk__in=[r['turn'] for r in refs]).values_list(*fields)}
        subjects, titles = defaultdict(list), defaultdict(list)
        details = events.filter(topic__products__turn=F('turn')).order_by('topic__name', 'intervals__pk')
        for turn, url, topic, parent, name, title in details.values_list(
                'turn', 'topic__products__url', 'topic_id', 'topic__parent_id', 'topic__name', 'intervals__title'):
            if parent:
                material.update([str(topic), str(parent)])
            if name not in subjects[turn, url]:
                subjects[turn, url].append(name)
            if title and title not in titles[turn, url]:
                titles[turn, url].append(title)
        for ref in refs:
            key = ref['turn'], ref['url']
            ref.update(session=sessions.get(ref['turn'], ''), topics=subjects[key], intervals=titles[key])
    return dict(start=start, end=end, lanes=timeline(events), artifacts=refs, branches=sorted(material))


def describe(turns, selected, session_rows=None, params=None, participants=None):
    items = {t.pk: dict(id=str(t.pk), name=t.name, auto=t.automatic, latest=t.changed, count=0,
                        parent=str(t.parent_id) if t.parent_id else None)
             for t in Topic.objects.filter(discarded=False)}
    matches = visible()
    if session_rows is not None:
        matches = matches.filter(turn__in=session_rows.order_by().values('pk'))
    for row in matches.values('topic_id').annotate(latest=Max('stamp'), count=Count('pk')):
        if item := items.get(row['topic_id']):
            latest = row['latest']
            if session_rows is None and not item['auto']:
                latest = max(latest, item['latest'])
            item.update(latest=latest, count=row['count'])
    parents = {int(t['parent']) for t in items.values() if t['parent']}
    if parents:
        totals = matches.annotate(root=Coalesce('topic__parent_id', 'topic_id')).filter(root__in=parents)
        for row in totals.values('root').annotate(latest=Max('stamp'), count=Count('turn', distinct=True)):
            item = items[row['root']]
            item.update(latest=row['latest'], count=row['count'])
    by_id = {turn['id']: turn for turn in turns}
    for link in highlights(visible()).filter(turn__in=by_id).only('turn', 'topic_id', 'accepted', 'reason'):
        by_id[link.turn].setdefault('subjects', []).append(dict(
            id=str(link.topic_id), explicit=bool(link.accepted) or link.reason == 'Registered artifact', reason=link.reason))
    ordered = sorted(items.values(), key=lambda t: -t['latest'])
    result = dict(items=ordered)
    if session_rows is not None:
        # Assignment and merge must still be able to introduce an existing topic.
        result['catalogue'] = [dict(id=t['id'], name=t['name'], parent=t['parent']) for t in ordered]
        result['items'] = [t for t in ordered if t['count']]
    interval = None
    if params and 'hours' in params:
        # A topic name focuses the plot. A span still opens in its surrounding overview.
        focused = selected and not params.get('interval')
        result['timeline'] = activity(family(matches, selected) if focused else matches, params)
        if focused and selected.parent_id:
            result['timeline']['lanes'].pop(str(selected.parent_id), None)
        if selected and params.get('interval'):
            spans = result['timeline']['lanes'].get(str(selected.pk), [])
            interval = next((span for span in spans if span['first'] == params['interval']), None)
            result['interval'] = interval
    if selected:
        from .scroll import _sessions
        sessions, links = set(), {}
        names = _sessions(int(time.monotonic() // 60))[0]
        if participants is not None and not params.get('interval'):
            entries = participants
        else:
            entries = selected_rows(sources(), selected, params.get('interval') if params else None)
        if session_rows is not None:
            entries = entries.filter(pk__in=session_rows.order_by().values('pk'))
        if interval:
            entries = entries.filter(timestamp_created__range=(interval['start'], interval['end']))
        elif 'timeline' in result and not params.get('interval'):
            window = result['timeline']
            entries = entries.filter(timestamp_created__gte=window['start'], timestamp_created__lt=window['end'])
        elif params and (bounds := time_bounds(params)):
            entries = entries.filter(timestamp_created__gte=bounds[0], timestamp_created__lt=bounds[1])
        fields = ('pk', 'timestamp_created', 'data__session_id', 'data__hostname', 'data__client')
        rows = list(entries.order_by('-timestamp_created').values_list(*fields))
        origins = {}
        for turn, stamp, native, host, client in rows:
            name = names.get((native, host, client))
            sessions.add(name or (host, native))
            origins[turn] = (stamp, name or host or client or '')
        # Include the source even if it is many pages behind the current turn.
        from .dialog_artifacts import products
        scoped = family(visible(), selected).filter(turn__in=list(origins))
        result['artifacts'] = products(selected, scoped)
        titles = defaultdict(list)
        marked = scoped.filter(turn__in=[ref['turn'] for ref in result['artifacts']],
                               intervals__isnull=False).order_by('intervals__pk')
        for turn, title in marked.values_list('turn', 'intervals__title'):
            if title not in titles[turn]:
                titles[turn].append(title)
        for ref in result['artifacts']:
            ref['stamp'], ref['session'] = origins[ref['turn']]
            ref['intervals'] = titles[ref['turn']]
        refs = scoped.exclude(artifacts={})
        for raw in refs.order_by('-stamp').values_list('artifacts', flat=True):
            for url, title in raw.items():
                links.setdefault(url, title)
        result['links'] = links
        result['stats'] = dict(count=len(rows), sessions=len(sessions),
                               first=rows[-1][1] if rows else None, last=rows[0][1] if rows else None)
    return result


def checked_name(value):
    name = ' '.join(value.split()) if isinstance(value, str) else ''
    if not topics.key(name) or len(name) > 80:
        raise ValueError("Use a topic name of up to 80 characters.")
    return name


def lookup(value):
    if not isinstance(value, str) or not value.isdecimal() or len(value) > 18:
        raise ValueError("Choose a topic.")
    try:
        return Topic.objects.get(pk=value, discarded=False)
    except Topic.DoesNotExist:
        raise ValueError("This topic is no longer available.") from None


def set_parent(topic, value):
    parent = lookup(value) if value else None
    if parent and (parent.pk == topic.pk or parent.parent_id or
                   topic.children.filter(discarded=False).exists()):
        raise ValueError('Only one level of subtopics is supported.')
    topic.parent = parent


def move(source, target, body):
    """File existing work under a subtopic or return it to its parent."""
    if source.parent_id != target.pk and target.parent_id != source.pk:
        raise ValueError('Choose a topic and one of its own subtopics.')

    def selection(name, kind):
        values = body.get(name, [])
        if not isinstance(values, list) or any(type(v) is not kind for v in values):
            raise ValueError('Invalid selection for ' + name)
        return set(values)

    intervals = selection('intervals', int)
    products = selection('products', int)
    aliases = selection('aliases', str)
    rejected = selection('rejected', str)
    refs = source.products.filter(pk__in=products)
    if (not aliases.issubset(source.aliases) or refs.count() != len(products) or
            target.products.filter(url__in=refs.values('url')).exists()):
        raise ValueError('Check aliases and product destinations before moving.')
    chosen = source.links.filter(intervals__in=intervals)
    if set(chosen.values_list('intervals', flat=True)) != intervals:
        raise ValueError('An interval is no longer on this topic.')
    turns = set(chosen.values_list('turn', flat=True)).union(refs.values_list('turn', flat=True))
    turns.update(source.links.filter(accepted=False, reason__in=rejected).values_list('turn', flat=True))
    links = source.links.filter(turn__in=turns)
    if (links.count() != len(turns) or
            set(links.values_list('intervals', flat=True)) - intervals - {None} or
            source.products.filter(turn__in=turns).exclude(pk__in=products).exists()):
        raise ValueError('Include all intervals and products sharing the selected turns.')
    existing = {link.turn: link for link in target.links.filter(turn__in=turns)}
    for link in links.filter(turn__in=existing):
        prior = existing[link.turn]
        if prior.accepted is False or link.accepted is False:
            raise ValueError('An explicit exclusion conflicts with this move.')
        prior.intervals.add(*link.intervals.all())
        link.intervals.clear()
        if link.accepted and prior.accepted is None:
            prior.accepted = True
            prior.save(update_fields=['accepted'])
        # The old inferred link can remain as evidence, but not a second assignment.
        if link.accepted:
            link.accepted = None
            link.save(update_fields=['accepted'])
    links.exclude(turn__in=existing).update(topic=target)
    refs.update(topic=target)
    source.aliases = [a for a in source.aliases if a not in aliases]
    target.aliases = sorted(set(target.aliases).union(aliases) - {target.name})
    target.automatic = False
    target.changed = time.time()
    target.save()


def merge(source, target):
    if target.pk == source.pk:
        raise ValueError("Choose a different topic.")
    if source.children.filter(discarded=False).exists():
        raise ValueError('Move the subtopics before merging this topic.')
    target.aliases = sorted(set(target.aliases + [source.name] + source.aliases))
    # Preserve each explicit choice. The destination decides conflicting edits.
    existing = {link.turn: link for link in target.links.all()}
    for link in source.links.all():
        prior = existing.get(link.turn)
        if not prior:
            continue
        for interval in link.intervals.all():
            interval.links.add(prior)
        if prior.accepted is None and link.accepted is not None:
            prior.accepted, prior.reason = link.accepted, link.reason
            prior.save(update_fields=['accepted', 'reason'])
    source.links.exclude(turn__in=existing).update(topic=target)
    # A hidden reference at the destination must not mask a visible one.
    # Preserve the original records of the retired topic.
    allowed = visible().filter(topic=target, turn__in=sources().values('pk')).values('turn')
    live_urls = set(target.products.filter(turn__in=allowed).values_list('url', flat=True))
    for ref in source.products.filter(turn__in=allowed):
        if ref.url not in live_urls:
            target.products.update_or_create(url=ref.url, defaults={
                'title': ref.title, 'turn': ref.turn, 'updated': ref.updated})
    source.discarded = True
    source.save(update_fields=['discarded'])


@transaction.atomic
def change(body):
    lock()
    op = body.get('action')
    if op in ('create', 'rename'):
        name = checked_name(body.get('name'))
        topic = Topic() if op == 'create' else lookup(body.get('id'))
        if any(topics.key(other) == topics.key(name) for other in
               Topic.objects.filter(discarded=False).exclude(pk=topic.pk).values_list('name', flat=True)):
            raise ValueError("That topic already exists.")
        if topic.name and topic.name != name and topic.name not in topic.aliases:
            topic.aliases = [*topic.aliases, topic.name]
        topic.name = name
        topic.automatic = False
        topic.changed = time.time()
        topic.save()
    else:
        topic = lookup(body.get('id'))
    if op == 'create' and body.get('parent'):
        set_parent(topic, body['parent'])
    if op == 'parent':
        set_parent(topic, body.get('parent'))
    elif op == 'move':
        move(topic, lookup(body.get('target')), body)
    elif op == 'merge':
        target = lookup(body.get('target'))
        merge(topic, target)
        topic = target
    elif op == 'discard':
        if topic.children.filter(discarded=False).exists():
            raise ValueError('Move the subtopics before discarding this topic.')
        topic.discarded = True
    elif op in ('assign', 'remove') or (op == 'create' and body.get('turn')):
        turn = body.get('turn')
        if not isinstance(turn, str) or len(turn) > 36:
            raise ValueError("Choose a dialog turn.")
        row = sources().filter(pk=turn).only('timestamp_created', 'content', 'data').first()
        if row is None:
            raise ValueError("This turn is unavailable for personal topics.")
        topic.links.update_or_create(turn=turn, defaults=dict(
            stamp=row.timestamp_created, accepted=op != 'remove', reason='',
            artifacts=topics.artifacts(row.content, row.data.get('scroll_links') or {})))
    elif op not in ('create', 'rename'):
        raise ValueError("Unknown topic action.")
    topic.changed = time.time()
    topic.automatic = False
    topic.save()
    return str(topic.pk)


@login_required
@never_cache
@require_POST
def edit(request):
    if not request.user.is_superuser:
        return JsonResponse({'error': 'Unavailable'}, status=403)
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError("Invalid action.")
        if body.get('action') == 'tag':
            from .scroll_tags import set_tag
            return JsonResponse(set_tag(body.get('turn'), body.get('tag'), body.get('enabled'),
                                        reader=True, notes=body.get('notes', '')))
        return JsonResponse({'id': change(body)})
    except ValueError as error:
        return JsonResponse({'error': str(error)}, status=400)


@transaction.atomic
def observe(days, seed, dry_run, incremental=False, *, discover=True):
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout = '12s'")
    lock()
    now = time.time()
    checkpoint = SysConfig.objects.filter(pk='dialog_topic_pass').first()
    last = checkpoint.timestamp_modified if checkpoint else 0
    edited = Topic.objects.filter(automatic=False, changed__gte=last).exists()
    if incremental and not edited and now - last < 3600:
        # The partial modification index also covers delayed delivery.
        from .scroll import dialog_rows
        if not dialog_rows().filter(context_id=CURRENT_DIALOG_CONTEXT,
                                    timestamp_modified__gte=last - 30).exists():
            return dict(turns=0, new_topics=0, new_links=0)
    # Follow new exchanges on a short rolling window. After an edit, revisit
    # the full seed interval with the corrected examples.
    if edited:
        days = max(days, 7)
    since = now - days * 86400
    changed = Q(timestamp_created__gte=since)
    if incremental and last:
        changed |= Q(timestamp_modified__gte=last - 30)
    rows = sources(boundaries=True).filter(changed).order_by('timestamp_created', 'id')
    fields = ('pk', 'timestamp_created', 'data__session_id', 'data__role', 'content',
              'data__scroll_links', 'data__hostname', 'data__phase')
    from .scroll import _sessions
    _, groups_by_name, _ = _sessions(int(time.monotonic() // 60))
    names = {}
    for name, natives in groups_by_name.items():
        for native in natives:
            names.setdefault(native, name)
    titles, turns = {}, {}
    boundaries = defaultdict(int)
    for pk, stamp, session, role, text, labels, host, phase in rows.values_list(*fields).iterator(500):
        # Peer messages start a new exchange but are never training text.
        if role == 'peer':
            boundaries[host, session] += 1
            continue
        text = dialog_text(role, text)
        if phase == 'commentary' or not text.strip():
            continue
        stream = (host, session or pk, boundaries[host, session])
        turns[pk] = topics.Turn(pk, stamp, stream, role, text, names.get(session, session or pk))
        if labels:
            titles[pk] = labels
    groups, spellings = topics.exchanges(turns.values())
    catalogue = list(Topic.objects.all())
    known = [term for t in catalogue for term in [t.name, *t.aliases]]
    for name, aliases in seed.items():
        if name not in known:
            catalogue.append(Topic(name=checked_name(name), aliases=[checked_name(a) for a in aliases]))
            known.extend([name, *aliases])
    if discover:
        # The operator's own name recurs in handoffs between sessions.
        speaker = dialog_attribution({'role': 'user'})['speaker'].split(' · ')[0]
        # A correction widens the matching pass, not the discovery backlog.
        fresh = {phrase for group in groups if group.turns[-1].time >= last
                 for phrase in group.phrases} if incremental else None
        for name in topics.discover(groups, spellings, [*known, speaker]):
            if fresh is None or topics.key(name) in fresh:
                catalogue.append(Topic(name=name))
    terms, new = {}, {}
    for index, item in enumerate(catalogue, 1):
        if item.discarded:
            continue
        ident = item.pk or -index
        terms[ident] = [item.name, *item.aliases]
        if not item.pk:
            new[ident] = item
    decisions = list(Association.objects.filter(accepted__isnull=False, topic__discarded=False)
                     .values_list('turn', 'topic_id', 'accepted'))
    examples = defaultdict(list)
    bodies = {pk: (body, names.get(session, session or pk))
              for pk, body, session in sources().filter(pk__in=[d[0] for d in decisions]).values_list(
                  'pk', 'content', 'data__session_id')}
    # The same incidental label is often repeated in discussion of a bad
    # suggestion. Require independent evidence in this session from now on.
    discounted, confirmed = defaultdict(set), defaultdict(set)
    for pk, ident, accepted in decisions:
        if pk not in bodies:
            continue
        body, scope = bodies[pk]
        examples[ident].append((accepted, body))
        words = ' ' + topics.key(body) + ' '
        evidence = confirmed if accepted else discounted
        for term in terms[ident]:
            phrase = topics.key(term)
            if f' {phrase} ' in words:
                evidence[scope, ident].add(phrase)
    for key, phrases in confirmed.items():
        discounted[key].difference_update(phrases)
    proposals = {(pk, ident): reason for pk, ident, reason in
                 topics.associations(groups, terms, examples, discounted=discounted)}
    prior = {(pk, ident): accepted for pk, ident, accepted in Association.objects.filter(
        stamp__gte=since, topic__discarded=False).values_list('turn', 'topic_id', 'accepted')}
    additions = proposals.keys() - prior.keys()
    generated = {ident for _, ident in additions if ident in new}
    summary = dict(turns=len(turns), new_topics=len(generated), new_links=len(additions))
    if dry_run:
        return summary
    from .scroll_tags import index
    index(turns)
    for ident in generated:
        new[ident].changed = now
        new[ident].save()
    links = {}
    batch = []
    for pk, ident in additions:
        if pk not in links:
            links[pk] = topics.artifacts(turns[pk].text, titles.get(pk, {}))
        batch.append(Association(topic_id=new[ident].pk if ident < 0 else ident,
            turn=pk, reason=proposals[pk, ident][:120], stamp=turns[pk].time, artifacts=links[pk]))
    Association.objects.bulk_create(batch, batch_size=500)
    SysConfig.objects.update_or_create(key='dialog_topic_pass', defaults={
        'timestamp_modified': now, 'value': str(now)})
    return summary
