"""Named, deliberately bounded reading intervals in private dialog."""
from collections import defaultdict

from django.db import transaction
from django.db.models import Q

from teamcomms.ui import topics
from .dialog import dialog_text
from .dialog_artifacts import prompt, resolve
from .models import DialogAssociation, DialogInterval
from .scroll_topics import lock, sources


@transaction.atomic
def curate(title, names, first, last=None, session_id=None, create_topics=False):
    """The caller evaluates the discussion. Dates or keyword hits cannot establish its value."""
    title = ' '.join(title.split())
    if not 1 <= len(title) <= 140 or not 1 <= len(names) <= 3:
        raise ValueError('Give a specific title of up to 140 characters and one to three topics.')
    if bool(last) == bool(session_id):
        raise ValueError('Supply an ending turn or your TJAI session UUID.')
    lock()
    if session_id:
        last = prompt(session_id).pk
    rows = sources()
    edges = rows.in_bulk([first, last])
    if len(edges) != 2:
        raise ValueError('Choose two different personal dialog turns.')
    start, end = edges[first], edges[last]
    native = start.data.get('session_id')
    if not native or not 0 <= end.timestamp_created - start.timestamp_created <= 86400:
        raise ValueError('Choose a focused interval in one session within a day.')
    block = rows.filter(data__session_id=native,
                        timestamp_created__range=(start.timestamp_created, end.timestamp_created))
    block = block.filter(Q(timestamp_created__gt=start.timestamp_created) | Q(pk__gte=first),
                         Q(timestamp_created__lt=end.timestamp_created) | Q(pk__lte=last))
    turns = []
    candidates = list(block.order_by('timestamp_created', 'id').only('content', 'data', 'timestamp_created')[:201])
    if len(candidates) > 200:
        raise ValueError('Choose a shorter discussion of up to 200 turns.')
    for row in candidates:
        if any(row.data.get(k) != start.data.get(k) for k in ('hostname', 'client')):
            continue
        body = dialog_text(row.data.get('role'), row.content)
        # An interleaved conversation can consist entirely of questions and
        # commentary. Let Scroll's Distilled view fold routine progress.
        if body.strip():
            turns.append(row)
    if not turns or turns[0].pk != first or turns[-1].pk != last:
        raise ValueError('Choose visible endpoints in one session within 200 turns.')
    prompts = sum(t.data['role'] == 'user' for t in turns)
    if prompts < 2 or prompts == len(turns):
        raise ValueError('Choose a discussion with at least two prompts and a reply.')

    selected = {resolve(str(name), create_topics) for name in names}
    if any(topics.key(title) == topics.key(t.name) for t in selected):
        raise ValueError('Describe what makes this interval worth returning to.')
    ids = [t.pk for t in turns]
    existing = {(a.topic_id, a.turn): a for a in DialogAssociation.objects.filter(
        topic__in=selected, turn__in=ids)}
    links, new = [], []
    for topic in selected:
        kept = []
        for row in turns:
            link = existing.get((topic.pk, row.pk))
            if link is None:
                link = DialogAssociation(topic=topic, turn=row.pk, stamp=row.timestamp_created,
                    reason='Curated interval', artifacts=topics.artifacts(
                        row.content, row.data.get('scroll_links') or {}))
                new.append(link)
            if link.accepted is not False:
                kept.append(link)
        if len(kept) < 3 or kept[0].turn != first or kept[-1].turn != last:
            raise ValueError('Reader corrections exclude part of this interval. Adjust the boundaries.')
        links.extend(kept)
    interval, _ = DialogInterval.objects.update_or_create(first=first, defaults={'title': title})
    DialogAssociation.objects.bulk_create(new)
    interval.links.set(links)
    return dict(first=first, last=last, turns=len(ids), topics=sorted(t.pk for t in selected))


def timeline(events):
    """Keep distinct decisions separate even when they are only minutes apart."""
    lanes = defaultdict(list)
    groups = defaultdict(list)
    marked = events.filter(intervals__isnull=False).order_by('stamp', 'turn', 'topic_id')
    inherited = defaultdict(set)
    for turn, stamp, topic, parent, key, title in marked.values_list(
            'turn', 'stamp', 'topic_id', 'topic__parent_id', 'intervals__pk', 'intervals__title'):
        groups[key, title].append((turn, stamp, topic))
        if parent:
            inherited[key].add((turn, stamp, parent))
    for (key, title), rows in groups.items():
        if inherited[key]:
            rows = sorted(set(rows).union(inherited[key]), key=lambda r: (r[1], r[0], r[2]))
        for topic, spans in topics.timeline(rows, gap=86400).items():
            for span in spans:
                if span['count'] >= 3:
                    lanes[topic].append(dict(span, title=title))
    return {topic: sorted(spans, key=lambda s: s['start']) for topic, spans in lanes.items() if spans}
