"""Operator-only recording and curation health. Machine updates share dialog authentication."""
import json
import math
import time

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Min, Q
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import DialogRun, DialogWork, SysConfig
from .dialog_context import CURRENT_DIALOG_CONTEXT

PREFIX = 'dialog_recorder_'


def report(data):
    try:
        host = data['host']
        counts = {key: data[key] for key in ('pending', 'errors', 'rejected')}
        if not isinstance(host, str) or not 0 < len(host.strip()) <= 160:
            raise ValueError
        if any(type(n) is not int or n < 0 for n in counts.values()):
            raise ValueError
        oldest = float(data['oldest'])
        if not math.isfinite(oldest) or oldest < 0:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        return JsonResponse({'error': 'Invalid recorder report'}, status=400)
    SysConfig.objects.update_or_create(key=PREFIX+host, defaults={
        'value': json.dumps(dict(counts, oldest=oldest)), 'timestamp_modified': time.time()})
    return JsonResponse({'status':'ok'})


@login_required
@never_cache
@require_safe
def health(request):
    if not request.user.is_superuser:
        return JsonResponse({'error':'Unavailable'}, status=403)
    now = time.time()
    hosts = [dict(host=r.key[len(PREFIX):], seen=r.timestamp_modified, **json.loads(r.value))
             for r in SysConfig.objects.filter(key__startswith=PREFIX).order_by('key')]
    queue = DialogWork.objects.aggregate(pending=Count('turn'), oldest=Min('stamp'),
        failed=Count('turn', filter=~Q(error='')), partial=Count('turn', filter=~Q(progress={})))
    runs = list(DialogRun.objects.filter(stamp__gte=now-86400).order_by('-stamp').values('stamp','counts'))
    usage = {key: sum(r['counts'].get(key, 0) for r in runs)
             for key in ('calls','input_tokens','cached_tokens','output_tokens','failures','exchanges','retries')}
    # Flash list prices per million. Display a range, never infer the actual invoice.
    usage['low'] = (.15*usage['input_tokens'] + .003*usage['cached_tokens'] + .60*usage['output_tokens'])/1e6
    sessions = []
    if request.GET.get('detail'):
        from .scroll import _sessions, dialog_rows
        names = _sessions(int(time.monotonic() // 60))[0]
        rows = dialog_rows().filter(context_id=CURRENT_DIALOG_CONTEXT,
            data__role__in=['user','assistant']).order_by()
        rows = rows.filter(data__session_id__in=list({key[0] for key in names}))
        grouped = rows.values('data__hostname','data__session_id','data__client').annotate(
            last=Max('timestamp_created'), arrival=Max('timestamp_modified'))
        grouped_names = {}
        for row in grouped:
            host, native, client = [row['data__'+k] or '' for k in ('hostname','session_id','client')]
            name = names.get((native, host, client))
            if name:
                item = grouped_names.setdefault((name, host), dict(name=name, host=host, last=0, arrival=0))
                for k in ('last','arrival'):
                    item[k] = max(item[k], row[k])
        sessions = sorted(grouped_names.values(), key=lambda row: -row['last'])
    last = runs[0]['stamp'] if runs else None
    notices = []

    def notice(text, detail, since=None):
        notices.append(dict(text=text, detail=detail, since=since))

    if not hosts:
        notice('No recorders have checked in', 'Scroll cannot confirm that new dialog is being saved.')
    for host in hosts:
        name = host['host']
        if host['rejected']:
            notice(f"Scroll rejected dialog from {name}",
                   'The recorder has kept the rejected uploads for review on this computer.')
        if host['errors']:
            notice(f"{name} could not recover dialog",
                   'Some turns may be missing. The recorder will retry pending uploads.')
        if host['pending'] and now-host['oldest'] > 180:
            notice(f"{name} has dialog waiting to upload",
                   'Some turns may appear late. Scroll will put them at their original times.',
                   host['oldest'])
    for host in hosts:
        if now-host['seen'] > 180:
            notice(f"{host['host']} stopped checking in",
                   'New dialog from this computer may be delayed. It may be asleep or offline.',
                   host['seen'])
    if queue['failed'] or (runs and runs[0]['counts'].get('failures')):
        notice('Some dialog still needs topic review',
               'Recent topics, tags and artifacts may be incomplete. The original dialog remains available.')
    elif not last or now-last > 3*3600:
        notice('Topic updates are delayed',
               'The automatic review has not run recently. New dialog may still need tags and topics.', last)
    return JsonResponse(dict(hosts=hosts, queue=queue, usage=usage, sessions=sessions,
                             last=last, warning=bool(notices), notices=notices))
