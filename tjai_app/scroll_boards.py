"""Whiteboard entries presented alongside dialog, never recorded as dialog."""
from datetime import datetime, timezone
from difflib import SequenceMatcher
import json
import re
import time
import uuid

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max, Q
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .dialog_context import TEAM_BOARD_CONTEXT
from .models import BoardComment, Context, Entry, EntryVersion, SysConfig, Tag, TeamBoardRevision

MY = '_myboard'
TC = '_tcboard'
BOARDS = {MY: 'My board', TC: 'TC board'}
TAG = 'scroll-board'
COMMENT_TAG = 'scroll-comment'
TC_URL = 'https://epic-devcloud.org/prod/teamcomms'


def board_filter(keys, user_id):
    ids = Tag.objects.filter(tag_name=TAG).values('entry_id')
    allowed = Q(pk__in=[])
    if MY in keys:
        allowed |= Q(data__scroll_board=MY, data__board_owner=str(user_id))
    if TC in keys:
        allowed |= Q(data__scroll_board=TC)
    return Q(pk__in=ids, deleted_at__isnull=True) & allowed


def mine(request):
    return Entry.objects.filter(board_filter([MY], request.user.pk))


def labels(data):
    return data.get('item_labels') or {'topic': '', 'tags': []}


def team_labels(state):
    topic = state.get('metadata', {}).get('scroll_topic', '')
    return {'topic': topic if isinstance(topic, str) else '',
            'tags': [tag for tag in state['tags'] if tag != TAG]}


def checked_labels(value):
    if not isinstance(value, dict):
        raise ValueError
    topic, tags = value.get('topic'), value.get('tags')
    if not isinstance(topic, str) or not isinstance(tags, list) or len(tags) > 49:
        raise ValueError
    for label in [topic, *tags]:
        if not isinstance(label, str) or len(label) > 80 or not label.isprintable() or label != label.strip():
            raise ValueError
    keys = {tag.casefold() for tag in tags}
    if keys.intersection({'', TAG, COMMENT_TAG}) or len(keys) != len(tags):
        raise ValueError
    return dict(topic=topic, tags=tags)


def label_choices(board, user):
    """Use Scroll's own all-session topic and tag populations, independent of the open board."""
    if board not in BOARDS:
        raise ValueError
    topics, tags, parents = {}, {}, {}
    if user.is_superuser:
        from . import scroll_tags, scroll_topics
        from .scroll import dialog_rows
        rows = dialog_rows()
        # The catalogue also contains unused topics. The visible items include
        # parents of used subtopics. Tag counts handle rejections and artifacts.
        used = scroll_topics.describe([], None, session_rows=rows)['items']
        names = {t['id']: t['name'] for t in used}
        for item in used:
            name = item['name']
            topics.setdefault(name.casefold(), name)
            if item['parent'] in names:
                parents[name] = names[item['parent']]
        for item in scroll_tags.counts(rows):
            tags.setdefault(item['tag'].casefold(), item['tag'])

    # Include new labels already assigned in Scroll, across both boards.
    # The same visibility check as the feed excludes other users' private items.
    notes = Entry.objects.filter(board_filter(BOARDS, user.pk)).order_by('-timestamp_modified', 'pk')
    for value in notes.values_list('data__item_labels', flat=True):
        if not value:
            continue
        topic = value.get('topic')
        if topic:
            topics.setdefault(topic.casefold(), topic)
        for tag in value.get('tags', []):
            if tag.casefold() not in (TAG, COMMENT_TAG):
                tags.setdefault(tag.casefold(), tag)
    return JsonResponse(dict(topics=list(topics.values()), tags=list(tags.values()), parents=parents))


def board_links(turns, user_id):
    """A single lookup for all source turns in this page, including preexisting items."""
    index = {row['id']: row for row in turns}
    if not index:
        return
    links = Entry.objects.filter(board_filter(BOARDS, user_id), data__board_owner=str(user_id)).filter(
        Q(data__board_origin__in=list(index)) | Q(data__board_parts__has_any_keys=list(index)))
    for pk, data in links.order_by('timestamp_created', 'pk').values_list('pk', 'data'):
        for origin in data.get('board_parts') or [data['board_origin']]:
            if origin in index:
                index[origin].setdefault('boardLinks', []).append({'id': pk, 'board': data['scroll_board']})


def board_versions(rows):
    """One lookup for the page. TJAI snapshots the previous state before a save."""
    private = [row.pk for row in rows if (row.data or {}).get('scroll_board') == MY]
    latest = dict(EntryVersion.objects.filter(entry_id__in=private).order_by().values('entry_id')
                  .annotate(high=Max('version_num')).values_list('entry_id', 'high')) if private else {}
    return {pk: latest.get(pk, 0) + 1 for pk in private}


def board_turn(row, user_id, access, versions):
    data = row.data
    key = data['scroll_board']
    href = (reverse('entry_detail', args=[row.pk]) if key == MY else
            f"{TC_URL}/entries/{data['tc_entry']}")
    own = data.get('board_owner') == str(user_id)
    title = data.get('tc_title' if key == TC else 'item_title') or ''
    text = row.content
    if key == TC and data.get('tc_title_added'):
        text = text.removeprefix(title + '\n\n')
    return dict(id=row.pk, time=row.timestamp_created, session=key, role='note',
                speaker=data.get('board_author', 'Me'), text=text, boardTitle=title, labels=labels(data),
                teamEntry=data.get('tc_entry'), teamRevision=data.get('tc_revision'),
                boardVersion=versions.get(row.pk, data.get('tc_revision')),
                teamTitle=data.get('tc_title'),
                boardUrl=href + '?board=tc' if key == TC else None,
                canDelete=own if key == MY else bool(access and (
                    access['id'] == data.get('tc_creator') or access['role'] == 'admin')),
                origin=data.get('board_origin') if own else None,
                originBoard=data.get('origin_board') if own else None,
                href=href, revision=row.timestamp_modified)


def comment_counts(turns):
    from django.db.models import Count
    notes = {t['id']: t for t in turns if t.get('boardVersion')}
    if notes:
        for pk, count in (BoardComment.objects.filter(entry_id__in=notes, removed=False)
                          .values_list('entry_id').annotate(n=Count('pk'))):
            notes[pk]['commentCount'] = count


def comments(request, body):
    from .dialog_people import sync_state
    from teamcomms.ui.rendering import render_body
    user = request.user
    key = str(uuid.UUID(body['id']))
    action = body['action']
    if action == 'comments':
        row = Entry.objects.filter(board_filter(BOARDS, user.pk), pk=key).first()
    else:
        # The team site alone can post or remove a shared comment.
        row = mine(request).select_for_update().filter(pk=key).first()
    if not row:
        return JsonResponse({'error': 'Board item unavailable.'}, status=404)
    private = row.data['scroll_board'] == MY
    rows = BoardComment.objects.filter(entry=row, removed=False)
    if action == 'post_comment':
        content = body['text'].strip()
        if not content or len(content) > 40000 or '\x00' in content:
            raise ValueError
        if row.timestamp_modified != body.get('revision'):
            return JsonResponse({'error': 'Item changed. Reopen the latest version before posting.'}, status=409)
        existing, created = BoardComment.objects.get_or_create(
            id=uuid.uuid5(uuid.UUID(key), str(uuid.UUID(body['key']))),
            defaults=dict(entry=row, content=content, author_id=str(user.pk),
                          author=user.get_full_name() or user.get_username(),
                          version=board_versions([row])[key], timestamp=datetime.now(timezone.utc)))
        if not created and (existing.removed or existing.content != content or existing.entry_id != key):
            return JsonResponse({'error': 'This comment has already been submitted.'}, status=409)
    if action == 'remove_comment':
        if body.get('confirmed') is not True:
            raise ValueError
        if not rows.filter(pk=uuid.UUID(body['comment']), author_id=str(user.pk), tc_revision=None).update(removed=True):
            return JsonResponse({'error': 'Comment unavailable.'}, status=404)
    viewer = str(user.pk) if private else sync_state().get('local_person_id') if user.is_superuser else None
    before = body.get('offset', 0)
    if type(before) is not int or before < 0:
        raise ValueError
    page = list(rows.order_by('-timestamp', '-pk')[before:before + 26])
    return JsonResponse({'count': rows.count(), 'more': len(page) > 25, 'items': [
        dict(id=str(c.pk), author=c.author, timestamp=c.timestamp, version=c.version,
             html=render_body(c.content), canDelete=c.author_id == viewer, revision=c.tc_revision)
        for c in page[:25]]})


def private_snapshots(row):
    return row.versions.filter(data__scroll_board=MY, data__board_owner=row.data['board_owner'])


def private_page(row, latest, before):
    # Snapshot timestamps mark replacement. The preceding snapshot therefore
    # dates the start of a version, with creation and current save at the ends.
    page = []
    if before > latest:
        page.append(dict(number=latest, author='Me', restored=bool(row.data.get('board_restored_from')),
                         timestamp=datetime.fromtimestamp(row.timestamp_modified, timezone.utc)))
    rows = list(private_snapshots(row).filter(version_num__lt=before).order_by('-version_num')
                .values_list('version_num', 'timestamp', 'data__board_restored_from')[:26])
    for i, (number, stamp, restored) in enumerate(rows[:25]):
        start = rows[i + 1][1] if i + 1 < len(rows) else row.timestamp_created
        page.append(dict(number=number, author='Me', restored=bool(restored),
                         timestamp=datetime.fromtimestamp(start, timezone.utc)))
    return page, len(rows) > 25 or len(page) > 25


def board_history(body, user_id):
    """Both editors use the same version contract. Never persist the draft."""
    row = Entry.objects.filter(board_filter(BOARDS, user_id), pk=str(uuid.UUID(body['id']))).first()
    if not row:
        return JsonResponse({'error': 'Board item unavailable.'}, status=404)
    private = row.data['scroll_board'] == MY
    if private:
        latest = board_versions([row])[row.pk]
    else:
        latest = row.data['tc_revision']
        revisions = TeamBoardRevision.objects.filter(entry=row)
        visible = revisions.filter(content__isnull=False)
    if body['action'] == 'history':
        before = body.get('before', latest + 1)
        if type(before) is not int or not 1 <= before <= latest + 1:
            raise ValueError
        if private:
            page, more = private_page(row, latest, before)
        else:
            page = list(visible.filter(number__lt=before).order_by('-number')
                        .values('number', 'timestamp', 'author', 'restored')[:26])
            more = len(page) > 25
        return JsonResponse({'revisions': page[:25], 'latest': latest, 'more': more,
                             'pending': not private and revisions.count() < latest})
    number = body.get('number')
    text = body.get('text')
    if (type(number) is not int or not 1 <= number <= latest or
            not isinstance(text, str) or (not private and len(text) > 40000)):
        raise ValueError
    if private:
        version = row if number == latest else private_snapshots(row).filter(version_num=number).first()
    else:
        version = visible.filter(number=number).first()
    if not version:
        return JsonResponse({'error': 'Revision unavailable.'}, status=404)
    old = version.content.replace('\r\n', '\n').replace('\r', '\n')
    changes = SequenceMatcher(None, old.split('\n'), text.split('\n')).get_opcodes()
    return JsonResponse({'title': version.data.get('item_title', '') if private else version.title,
                         'content': old, 'changes': changes,
                         'labels': labels(version.data) if private else version.labels})


@login_required
@never_cache
@require_POST
@transaction.atomic
def save(request):
    from .scroll import dialog_rows
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError
        if body.get('action') in ('comments', 'post_comment', 'remove_comment'):
            return comments(request, body)
        if body.get('action') == 'label_choices':
            return label_choices(body.get('board'), request.user)
        if body.get('action') in ('history', 'compare'):
            return board_history(body, request.user.pk)
        content = body.get('text')
        if body.get('action') == 'preview':
            from teamcomms.ui.rendering import render_body
            if not isinstance(content, str) or '\x00' in content:
                raise ValueError
            return JsonResponse({'html': render_body(content)})
        if body.get('action') == 'delete':
            from .services import delete_entry
            if body.get('confirmed') is not True or not body.get('id'):
                raise ValueError
            row = mine(request).select_for_update().filter(pk=str(uuid.UUID(body['id']))).first()
            if not row:
                return JsonResponse({'error': 'Board item unavailable.'}, status=404)
            if row.timestamp_modified != body.get('revision'):
                return JsonResponse({'error': 'Item changed. Reload before deleting.'}, status=409)
            result = delete_entry(row.pk, row.content, source='scroll')
            if not result.get('deleted'):
                return JsonResponse({'error': 'Unable to delete board item.'}, status=409)
            return JsonResponse({'deleted': True})
        draft = body.get('teamDraft') is True
        if draft and (body.get('id') or not body.get('origin')):
            raise ValueError
        title = body.get('title', '')
        if not isinstance(title, str) or len(title) > 240 or any(c in title for c in '\r\n\x00'):
            return JsonResponse({'error': 'Use a single line of up to 240 characters for the title.'}, status=400)
        only_labels = body.get('action') == 'labels'
        restoring = body.get('action') == 'restore'
        if restoring:
            if not body.get('id') or body.get('confirmed') is not True or type(body.get('number')) is not int:
                raise ValueError
        elif only_labels:
            if not body.get('id') or 'labels' not in body:
                raise ValueError
        elif not draft and (not isinstance(content, str) or not content.strip() or '\x00' in content):
            return JsonResponse({'error': 'Enter a board item.'}, status=400)
        now = time.time()
        if body.get('id'):
            row = mine(request).select_for_update().filter(pk=str(uuid.UUID(body['id']))).first()
            if not row:
                return JsonResponse({'error': 'Board item unavailable.'}, status=404)
            if body.get('revision') != row.timestamp_modified:
                return JsonResponse({'error': 'This item changed. Keep your text and reopen the item.'}, status=409)
            if restoring:
                number = body['number']
                if not 1 <= number < board_versions([row])[row.pk]:
                    raise ValueError
                snapshot = private_snapshots(row).filter(version_num=number).first()
                if not snapshot:
                    return JsonResponse({'error': 'Revision unavailable.'}, status=404)
                content = snapshot.content
                row.data = {**row.data, 'board_restored_from': number, 'item_labels': labels(snapshot.data),
                            'item_title': snapshot.data.get('item_title', '')}
            else:
                row.data.pop('board_restored_from', None)
                if only_labels:
                    content = row.content
                elif 'title' in body:
                    row.data['item_title'] = title.strip()
                if 'labels' in body:
                    row.data['item_labels'] = checked_labels(body['labels'])
            row.content = content
            row.timestamp_modified = now
            row.is_dirty = 1
            row.save(update_fields=['content', 'data', 'timestamp_modified', 'is_dirty'])
        else:
            data = {'scroll_board': MY, 'board_owner': str(request.user.pk), 'item_title': title.strip()}
            if body.get('origin'):
                origin = str(uuid.UUID(body['origin']))
                parts = body.get('parts', [origin])
                if not isinstance(parts, list) or not 1 <= len(parts) <= 500 or origin not in parts:
                    raise ValueError
                ids = {str(uuid.UUID(part)) for part in parts}
                if dialog_rows().filter(pk__in=ids).count() != len(ids):
                    allowed = MY if body.get('teamDraft') else TC
                    if len(ids) != 1 or not Entry.objects.filter(board_filter([allowed], request.user.pk), pk=origin).exists():
                        raise ValueError
                    data['origin_board'] = allowed
                data['board_origin'] = origin
                if len(ids) > 1:
                    data['board_parts'] = sorted(ids)
            if draft:
                # The random reference crosses the boundary. The source IDs stay here.
                token = str(uuid.UUID(body['reference'])) if 'reference' in body else str(uuid.uuid4())
                if SysConfig.objects.filter(key='scroll_draft_' + token).exists():
                    return JsonResponse({'error': 'Draft reference already used.'}, status=409)
                SysConfig.objects.create(key='scroll_draft_' + token, value=json.dumps(data), timestamp_modified=now)
                return JsonResponse({'reference': token})
            if 'labels' in body:
                data['item_labels'] = checked_labels(body['labels'])
            row = Entry.objects.create(id=str(uuid.uuid7()), kind='memory', content=content,
                                       data=data, timestamp_created=now, timestamp_modified=now)
            Tag.objects.create(tag_name=TAG, entry=row)
        return JsonResponse({'id': row.pk, 'version': board_versions([row])[row.pk],
                             'revision': row.timestamp_modified})
    except (ValueError, TypeError, AttributeError, KeyError):
        return JsonResponse({'error': 'Invalid item or source turn.'}, status=400)


def cache_revision(pk, entry, author):
    state = entry['state']
    visible = TAG in state['tags'] and state['status'] == 'active'
    content = re.sub(r'\n\n<!-- scroll-ref:[0-9a-f-]{36} -->\s*$', '', state['content']) if visible else None
    if entry.get('next_content_offset') is not None:
        raise ValueError('Incomplete board revision')
    TeamBoardRevision.objects.update_or_create(
        entry_id=pk, number=entry['revision'], defaults=dict(
            author=author, timestamp=datetime.fromisoformat(entry['created_at']),
            restored=bool(entry.get('restored_from')), content=content,
            labels=team_labels(state) if visible else {},
            title=(state.get('title') or '') if visible else None))


def project(source, entry, author):
    """Refresh a local read-only copy. Revisions retain one stable Scroll ID."""
    identity = str(uuid.UUID(entry['entry_id']))
    state = entry['state']
    if TAG not in state['tags'] or state['status'] != 'active' or entry.get('next_content_offset') is not None:
        raise ValueError('Invalid board item')
    stamp = datetime.fromisoformat(entry.get('modified_at') or entry['created_at']).timestamp()
    created_at = datetime.fromisoformat(entry.get('entry_created_at') or entry['created_at']).timestamp()
    pk = str(uuid.uuid5(uuid.NAMESPACE_URL, f'{source}/entries/{identity}'))
    data = dict(scroll_board=TC, tc_entry=identity, tc_revision=entry['revision'],
                tc_creator=entry.get('creator_id'), board_author=author)
    title = state.get('title') or ''
    content = state['content']
    marker = re.search(r'\n\n<!-- scroll-ref:([0-9a-f-]{36}) -->\s*$', content)
    reference = (state.get('metadata') or {}).get('scroll_ref') or (marker[1] if marker else None)
    if marker:
        content = content[:marker.start()]
    data['item_labels'] = team_labels(state)
    data['tc_title'] = title
    data['tc_title_added'] = bool(title and not content.startswith(title))
    if title and not content.startswith(title):
        content = title + '\n\n' + content
    with transaction.atomic():
        previous = Entry.objects.filter(pk=pk).values_list('data', flat=True).first() or {}
        if previous.get('board_owner'):
            data.update({k: v for k, v in previous.items() if (k.startswith('board_') and k != 'board_author') or k == 'origin_board'})
        elif isinstance(reference, str) and re.fullmatch('[0-9a-f-]{36}', reference):
            pending = SysConfig.objects.select_for_update().filter(key='scroll_draft_' + reference).first()
            if pending:
                data.update({k: v for k, v in json.loads(pending.value).items() if k.startswith('board_') or k == 'origin_board'})
                pending.delete()
        context, _ = Context.objects.get_or_create(name=TEAM_BOARD_CONTEXT, defaults={
            'title': 'TC board', 'timestamp_created': stamp, 'timestamp_modified': stamp})
        row, created = Entry.objects.update_or_create(pk=pk, defaults=dict(
            timestamp_created=created_at, timestamp_modified=stamp, data=data, content=content,
            context=context, kind='memory', is_dirty=0, deleted_at=None))
        if created:
            Tag.objects.create(tag_name=TAG, entry=row)
        cache_revision(pk, entry, author)
    return pk
