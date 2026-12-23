"""Tags written in diary text as `:tag` (docs/diary.md).

A diary entry's tags are ordinary rows of the tags table. Saving the entry adds the tags its text has and removes
those the text no longer has; a tag set by hand in the tags field, never in the text, stays.
"""
import re

from django.db.models import Count
from django.db.models.fields.json import KeyTextTransform

# A colon at a line start or after white space, then a letter and at least one more character: `:D` is no tag.
TAG_RE = re.compile(r'(?:^|\s):([a-zA-Z][a-zA-Z0-9_-]+)')
ITEM_RE = re.compile(r'^\s*([-*+]|\d+[.)])\s+(.*)$')
HEADER_RE = re.compile(r'^\s*#+\s+')
# Marks a writer puts on an entry, not a subject of the diary.
WRITER_TAGS = ('fromai',)


def is_diary(entry):
    data = entry.data if isinstance(entry.data, dict) else {}
    return entry.context_id == 'diary' and str(data.get('entry_id') or '').startswith('diary-')


def text_tags(text):
    return set(TAG_RE.findall(text or ''))


def resolve(tags, old_text, new_text):
    """The tags an entry has after its text changes from old_text to new_text."""
    return (set(tags) - text_tags(old_text)) | text_tags(new_text)


def sync(entry, old_text):
    """Bring the stored tags in line with the entry's text. Returns the tags added and removed."""
    from .models import Tag
    have = set(Tag.objects.filter(entry_id=entry.pk).values_list('tag_name', flat=True))
    want = resolve(have, old_text, entry.content)
    for name in sorted(want - have):
        Tag.objects.create(tag_name=name, entry_id=entry.pk)
    if have - want:
        Tag.objects.filter(entry_id=entry.pk, tag_name__in=have - want).delete()
    return want - have, have - want


def diary_entries():
    """The diary's entries (entry_id 'diary-YYYY-MM-DD'), with that id as `eid`. ISO dates sort as text."""
    from .models import Entry
    return Entry.objects.filter(
        context_id='diary', kind='journal', deleted_at__isnull=True,
        data__entry_id__startswith='diary-',
    ).annotate(eid=KeyTextTransform('entry_id', 'data'))


def counts():
    """Each tag on the diary's entries with its number of days, by name."""
    from .models import Tag
    return list(Tag.objects.filter(entry_id__in=diary_entries().values('pk'))
                .exclude(tag_name__in=WRITER_TAGS)
                .values('tag_name').annotate(days=Count('entry_id', distinct=True)).order_by('tag_name'))


def by_entry(entries):
    """The tags of each of these entries by its id, in name order."""
    from .models import Tag
    found = {}
    for pk, name in (Tag.objects.filter(entry_id__in=[entry.pk for entry in entries])
                     .exclude(tag_name__in=WRITER_TAGS)
                     .order_by('tag_name').values_list('entry_id', 'tag_name').distinct()):
        found.setdefault(pk, []).append(name)
    return found


def passages(text, tag):
    """The lines of a text that contain a tag, as markdown, one passage per top line.

    A line in a list comes with the items it is nested under, from the outermost down; items beside it are left out.
    The top line loses its list or header mark, and the items below it form a list.
    """
    shown = {}      # line number -> (depth, marker, text)
    above = []      # the list items open at this line: (indent, line number, depth, marker, text)
    for number, line in enumerate(text.expandtabs(4).split('\n')):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        item = ITEM_RE.match(line)
        while above and above[-1][0] >= indent:
            above.pop()
        depth = len(above)
        marker, words = item.groups() if item else ('', HEADER_RE.sub('', line).strip())
        if tag in text_tags(line):
            shown.update({n: (d, m, w) for _, n, d, m, w in above})
            shown[number] = (depth, marker, words.strip())
        if item:
            above.append((indent, number, depth, marker, words.strip()))
    found = []
    for number in sorted(shown):
        depth, marker, words = shown[number]
        if not depth:
            found.append([words])
        elif marker:
            if len(found[-1]) == 1:
                found[-1].append('')
            found[-1].append('  ' * (depth - 1) + f'{marker} {words}')
        else:       # a further line of the item above it
            found[-1][-1] += '  '
            found[-1].append('  ' * (depth - 1) + words)
    return ['\n'.join(lines) for lines in found]


def tagged(tag):
    """The entries carrying a tag, newest first, each with its tags and the passages of its body that contain it."""
    from .models import Tag
    entries = list(diary_entries().filter(
        pk__in=Tag.objects.filter(tag_name=tag).values('entry_id')).order_by('-eid'))
    tags = by_entry(entries)
    for entry in entries:
        title, _, body = (entry.content or '').partition('\n')
        yield entry.eid, title, tags.get(entry.pk, []), passages(body, tag)
