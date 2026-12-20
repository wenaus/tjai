"""Per-reader Scroll position in team messages and each board, independent of delivery."""
import json
import time

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from .dialog_context import TEAMCOMMS_DIALOG_CONTEXT
from .models import Entry, SysConfig
from .scroll_boards import BOARDS, board_filter


def _record(user_id, lock=False):
    now = time.time()
    rows = SysConfig.objects.select_for_update() if lock else SysConfig.objects
    # Old traffic predating the first visit should not light up every selector.
    return rows.get_or_create(key=f'scroll_seen_{user_id}', defaults={
        'value': json.dumps({'start': now}), 'timestamp_modified': now})[0]


def _activity(user_id, state):
    from .scroll import TEAMCOMMS, AI_HI, dialog_rows
    for key in (TEAMCOMMS, *BOARDS):
        through, seen = state.get(key, [state['start'], {}])
        if key == TEAMCOMMS:
            rows = dialog_rows().filter(context_id=TEAMCOMMS_DIALOG_CONTEXT).exclude(AI_HI)
            field = 'timestamp_created'
        else:
            rows = Entry.objects.filter(board_filter([key], user_id))
            field = 'timestamp_modified'
        recent = rows.filter(**{field + '__gt': through}).values_list('pk', field)
        yield key, through, seen, dict(recent)


def highlight(user_id, choices, turns):
    state = json.loads(_record(user_id).value)
    for key, _, seen, recent in _activity(user_id, state):
        pending = {pk: stamp for pk, stamp in recent.items() if seen.get(pk) != stamp}
        if pending and key in choices:
            choices[key]['unread'] = len(pending)
            for turn in turns:
                if turn['session'] == key and turn['id'] in pending:
                    turn['unread'] = pending[turn['id']]


@login_required
@require_POST
@transaction.atomic
def mark_seen(request):
    try:
        viewed = json.loads(request.body)
        if not isinstance(viewed, dict) or len(viewed) > 100:
            raise ValueError
    except ValueError:
        return JsonResponse({'error': 'Invalid read list'}, status=400)
    record = _record(request.user.pk, lock=True)
    state = json.loads(record.value)
    for key, through, seen, recent in _activity(request.user.pk, state):
        # Keep gaps when jumping to the bottom. After catching up, only one
        # timestamp is needed. A stale tab cannot acknowledge a newer revision.
        read = {pk: stamp for pk, stamp in recent.items()
                if seen.get(pk) == stamp or viewed.get(pk) == stamp}
        missing = [stamp for pk, stamp in recent.items() if pk not in read]
        first = min(missing, default=float('inf'))
        through = max([through] + [stamp for stamp in read.values() if stamp < first])
        state[key] = [through, {pk: stamp for pk, stamp in read.items() if stamp > through}]
    record.value = json.dumps(state)
    record.timestamp_modified = time.time()
    record.save(update_fields=['value', 'timestamp_modified'])
    return JsonResponse({'ok': True})
