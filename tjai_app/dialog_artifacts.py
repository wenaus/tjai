"""Personal dialog references deliberately selected and titled by an assistant."""
import time
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import F

from teamcomms.ui.topics import artifacts
from .comms_models import LLMSession
from .models import DialogArtifact, DialogTopic
from .scroll_topics import checked_name, family, former_topic, lock, sources, visible


def products(topic, authorized=None):
    if authorized is None:
        authorized = family(visible(), topic).filter(turn__in=sources().values('pk'))
    return list(product_rows(authorized, '-topic__products__updated', 'topic__products__pk'))


def timeline_products(events):
    """Date a reference by its visible source turn in this window, not when it was saved."""
    return product_rows(events, 'stamp', '-topic__products__updated', 'topic__products__pk', dated=True)


def product_rows(events, *order, dated=False):
    refs = events.filter(topic__products__turn=F('turn')).order_by(*order)
    # One turn can register the same destination under several topics.
    seen = set()
    for ref in refs.values('turn', 'stamp', url=F('topic__products__url'),
                           title=F('topic__products__title')):
        key = (ref['turn'], ref['url'])
        if key not in seen:
            seen.add(key)
            if not dated:
                ref.pop('stamp')
            yield ref


def resolve(value, create=False):
    name = checked_name(value)
    query = {'pk': int(name)} if name.isdecimal() and len(name) <= 18 else {'name__iexact': name}
    topic = DialogTopic.objects.filter(**query).first()
    if (topic is None or topic.discarded) and not name.isdecimal():
        topic = former_topic(name)
    if topic is None and create and not name.isdecimal():
        return DialogTopic.objects.create(name=name, changed=time.time(), automatic=False)
    if not topic or topic.discarded:
        raise ValueError(f'Unknown or discarded topic “{name}”. Use list_dialog_topics.')
    return topic


def catalogue(topic=None):
    result = {'topics': list(DialogTopic.objects.filter(discarded=False).order_by('name').values(
        'id', 'name', 'parent_id'))}
    if topic:
        result['artifacts'] = products(resolve(topic))
    return result


def prompt(session_id):
    session = LLMSession.objects.filter(pk=session_id).first()
    if not session or not session.native_id:
        raise ValueError('Supply your TJAI session UUID or the source turn_id.')
    # A peer dispatch can start unrelated work hours after the user prompt.
    turn = sources(boundaries=True).filter(
        data__hostname=session.host, data__session_id=session.native_id,
        data__role__in=['user', 'peer']).order_by('-timestamp_created', '-id').first()
    if turn and turn.data['role'] == 'peer':
        raise ValueError('A peer message followed the last user prompt. Supply an explicit turn_id.')
    if not turn:
        raise ValueError('No personal prompt recorded for that session. Supply a source turn_id.')
    return turn


def validate(item):
    url = item.get('url')
    title = item.get('title')
    names = item.get('topics')
    if not isinstance(url, str) or len(url) > 2048 or '\\' in url or any(c.isspace() for c in url):
        raise ValueError('Invalid destination.')
    try:
        URLValidator(schemes=['https', 'http'])(url)
        parsed = urlsplit(url)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError('Credentials are not allowed.')
    except (ValidationError, ValueError):
        raise ValueError('Use an HTTP(S) URL without credentials.') from None
    title = ' '.join(title.split()) if isinstance(title, str) else ''
    if (not title or title.casefold() in {
            'mail', 'email', 'link', 'here', 'document', 'file', 'results', 'report', 'source'}
            or title.lower().startswith(('http://', 'https://'))):
        raise ValueError('Give this reference a descriptive title.')
    if not isinstance(names, list) or not names:
        raise ValueError('Provide a list of topic names or IDs.')
    return url, title, names


@transaction.atomic
def register(items, session_id=None, create_topics=False):
    """Use the triggering prompt during a reply, or a recorded turn for retrospective work."""
    if not items:
        raise ValueError('Supply at least one reference.')
    lock()
    if len(items) > 30:
        saved = []
        for pos in range(0, len(items), 30):
            saved.extend(register(items[pos:pos+30], session_id, create_topics)['saved'])
        return {'saved': saved}
    ids = {i['turn_id'] for i in items if isinstance(i.get('turn_id'), str)}
    rows = sources().in_bulk(ids)
    current = None
    saved = []
    for item in items:
        url, title, names = validate(item)
        if 'turn_id' in item:
            pk = item['turn_id']
            turn = rows.get(pk) if isinstance(pk, str) else None
            if not turn:
                raise ValueError('Source turn unavailable.')
        else:
            if not session_id:
                raise ValueError('Provide session_id or a turn_id for each reference.')
            if current is None:
                current = prompt(session_id)
            turn = current
        references = artifacts(turn.content, turn.data.get('scroll_links') or {})
        if turn.data.get('role') == 'assistant' and url not in references:
            raise ValueError('This destination does not appear in the cited assistant turn.')
        for name in names:
            topic = resolve(str(name), create_topics) if isinstance(name, (str, int)) else None
            if not topic:
                raise ValueError('Expected a topic name or ID.')
            link, _ = topic.links.get_or_create(turn=turn.pk, defaults={
                'stamp':turn.timestamp_created, 'artifacts':references, 'reason':'Registered artifact'})
            if link.accepted is False:
                raise ValueError('The reader removed this turn from the topic.')
            product, created = DialogArtifact.objects.get_or_create(topic=topic, url=url,
                defaults=dict(title=title, turn=turn.pk, updated=time.time()))
            if not created and (product.title != title or product.turn != turn.pk):
                product.title, product.turn, product.updated = title, turn.pk, time.time()
                product.save(update_fields=['title', 'turn', 'updated'])
            saved.append(dict(id=product.pk, topic=topic.pk, turn=turn.pk))
    return {'saved':saved}
