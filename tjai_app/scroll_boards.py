"""Whiteboard entries presented alongside dialog, never recorded as dialog."""
from datetime import datetime
import json
import time
import uuid

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .dialog_context import TEAM_BOARD_CONTEXT
from .models import Context, Entry, Tag

MY = '_myboard'
TC = '_tcboard'
BOARDS = {MY: 'My board', TC: 'TC board'}
TAG = 'scroll-board'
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


def board_turn(row):
    data = row.data
    key = data['scroll_board']
    href = (reverse('entry_detail', args=[row.pk]) if key == MY else
            f"{TC_URL}/entries/{data['tc_entry']}")
    return dict(id=row.pk, time=row.timestamp_created, session=key, role='note',
                speaker=data.get('board_author', 'Me'), text=row.content,
                origin=data.get('board_origin'), originBoard=data.get('origin_board'), href=href, revision=row.timestamp_modified)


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
        content = body.get('text')
        if not isinstance(content, str) or not content.strip() or len(content) > 40000 or '\x00' in content:
            return JsonResponse({'error': 'Enter between 1 and 40,000 characters.'}, status=400)
        now = time.time()
        if body.get('id'):
            row = mine(request).select_for_update().filter(pk=str(uuid.UUID(body['id']))).first()
            if not row:
                return JsonResponse({'error': 'Board item unavailable.'}, status=404)
            if body.get('revision') != row.timestamp_modified:
                return JsonResponse({'error': 'This item changed. Keep your text and reopen the item.'}, status=409)
            row.content = content
            row.timestamp_modified = now
            row.is_dirty = 1
            row.save(update_fields=['content', 'timestamp_modified', 'is_dirty'])
        else:
            data = {'scroll_board': MY, 'board_owner': str(request.user.pk)}
            if body.get('origin'):
                origin = str(uuid.UUID(body['origin']))
                if not dialog_rows().filter(pk=origin).exists():
                    if not Entry.objects.filter(board_filter([TC], request.user.pk), pk=origin).exists():
                        raise ValueError
                    data['origin_board'] = TC
                data['board_origin'] = origin
            row = Entry.objects.create(id=str(uuid.uuid7()), kind='memory', content=content,
                                       data=data, timestamp_created=now, timestamp_modified=now)
            Tag.objects.create(tag_name=TAG, entry=row)
        return JsonResponse({'id': row.pk})
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({'error': 'Invalid item or source turn.'}, status=400)


def project(source, entry, author):
    """Refresh a local read-only copy. Revisions retain one stable Scroll ID."""
    identity = str(uuid.UUID(entry['entry_id']))
    state = entry['state']
    if TAG not in state['tags'] or state['status'] != 'active' or entry.get('next_content_offset') is not None:
        raise ValueError('Invalid board item')
    stamp = datetime.fromisoformat(entry.get('modified_at') or entry['created_at']).timestamp()
    pk = str(uuid.uuid5(uuid.NAMESPACE_URL, f'{source}/entries/{identity}'))
    data = dict(scroll_board=TC, tc_entry=identity, tc_revision=entry['revision'], board_author=author)
    title = state.get('title') or ''
    content = state['content']
    if title and not content.startswith(title):
        content = title + '\n\n' + content
    with transaction.atomic():
        context, _ = Context.objects.get_or_create(name=TEAM_BOARD_CONTEXT, defaults={
            'title': 'TC board', 'timestamp_created': stamp, 'timestamp_modified': stamp})
        row, created = Entry.objects.update_or_create(pk=pk, defaults=dict(
            timestamp_created=stamp, timestamp_modified=stamp, data=data, content=content,
            context=context, kind='memory', is_dirty=0, deleted_at=None))
        if created:
            Tag.objects.create(tag_name=TAG, entry=row)
    return pk
