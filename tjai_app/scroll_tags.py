"""Private cross-topic filters on individual dialog turns."""
from collections import defaultdict
import re

from django.db import transaction
from django.db.models import Count, F

from .models import DialogTurnTag
from .scroll_topics import lock, sources, visible


TAGS = ('Status', 'Artifact', 'Design', 'Idea', 'Decision', 'Guidance', 'Handoff')
_HEADING = re.compile(
    r'(?im)^[ \t]*(?:#{1,4} +)?(?:\*\*)?(?:current |project |LLM |agent )?'
    r'(status(?: (?:at|as of) [^:\n]{0,40}(?::\d\d[^:\n]{0,20})?)?|'
    r'design(?: options| alternatives| trade-offs)?|idea|decision|guidance)'
    r'(?:\*\*)?[ \t]*(?::|[—–]|$)')


def suggestions(text):
    """Prefer explicit section headings over mentions in ordinary prose."""
    if len(text) < 100:
        return set()
    prose = re.sub(r'(?ms)^(?:~~~|\x60\x60\x60).*?(?:^(?:~~~|\x60\x60\x60)|\Z)', '', text)
    return {m[1].split()[0].title() for m in _HEADING.finditer(prose)
            if len(prose[m.end():].strip()) >= 45}


def index(turns):
    candidates = [DialogTurnTag(turn=pk, tag=tag)
                  for pk, turn in turns.items() if turn.role == 'assistant'
                  for tag in suggestions(turn.text)]
    DialogTurnTag.objects.bulk_create(candidates, ignore_conflicts=True, batch_size=500)


def artifact_links():
    # The registered source is authoritative even when the URL came later.
    return visible().filter(topic__products__turn=F('turn'))


def counts(rows):
    """Count turns before tag selection and pagination, including multi-tag turns."""
    ids = rows.order_by().values('pk')
    totals = dict(DialogTurnTag.objects.filter(turn__in=ids).exclude(accepted=False)
                  .values_list('tag').annotate(n=Count('turn')))
    # One source can have several products registered under multiple topics.
    totals['Artifact'] = artifact_links().filter(turn__in=ids).values('turn').distinct().count()
    return [{'tag': tag, 'count': totals[tag]}
            for tag in sorted(TAGS, key=lambda t: (-totals.get(t, 0), t)) if totals.get(tag)]


def tagged(rows, tag):
    if tag not in TAGS:
        raise ValueError('Unknown dialog tag.')
    hits = (artifact_links() if tag == 'Artifact' else
            DialogTurnTag.objects.filter(tag=tag).exclude(accepted=False))
    return rows.filter(pk__in=hits.values('turn'))


def decorate(turns):
    eligible = {t['id']:t for t in turns if t.get('topicEligible')}
    found = defaultdict(set)
    for pk in artifact_links().filter(turn__in=eligible).values_list('turn', flat=True):
        found[pk].add('Artifact')
    for pk, tag, notes in DialogTurnTag.objects.filter(turn__in=eligible).exclude(
            accepted=False).values_list('turn', 'tag', 'notes'):
        found[pk].add(tag)
        if tag == 'Handoff' and notes:
            eligible[pk]['handoff'] = notes
    for pk, tags in found.items():
        eligible[pk]['tags'] = [tag for tag in TAGS if tag in tags]


@transaction.atomic
def set_tag(turn, tag, enabled, *, reader=False, notes=''):
    if tag not in TAGS or tag == 'Artifact' or type(enabled) is not bool:
        raise ValueError('Choose a descriptive tag. Artifact follows registered references.')
    if not isinstance(notes, str) or len(notes) > 12000 or (notes and tag != 'Handoff'):
        raise ValueError('Only a handoff can have notes, up to 12000 characters.')
    lock()
    if not isinstance(turn, str) or not sources().filter(pk=turn).exists():
        raise ValueError('Choose a recorded personal dialog turn.')
    key = dict(turn=turn, tag=tag)
    row, _ = DialogTurnTag.objects.get_or_create(**key)
    if not reader and row.accepted is False:
        raise ValueError('The reader removed this tag.')
    if tag == 'Handoff' and enabled:
        if notes.strip() and not reader and row.notes and row.notes != notes.strip():
            raise ValueError('A handoff already exists for this turn.')
        row.notes = notes.strip() or row.notes
        if not row.notes:
            raise ValueError('Write a handoff note.')
    if reader:
        row.accepted = enabled
    row.save()
    return dict(**key, enabled=enabled)
