"""Bounded review of new exchanges for personal Scroll."""
from collections import Counter
import json
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from tjai_app import dialog_curation as curator
from tjai_app.models import AppLog, DialogWork, DialogRun


class Command(BaseCommand):
    help = 'Plan pending exchanges locally. Use --dry-run or --apply to call the assessment model.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=7)
        parser.add_argument('--session', help='Restrict to one session name or native ID')
        parser.add_argument('--limit', type=int, default=1, help='Maximum model calls')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true', help='Review and validate without committing')
        mode.add_argument('--apply', action='store_true', help='Commit each successful batch')

    def handle(self, *args, **opts):
        if opts['days'] < 1 or opts['limit'] < 1:
            raise CommandError('Choose positive days and a positive call budget.')
        totals = Counter(calls=0)
        failed = 0
        try:
            batches = curator.pending(opts['days'], time.time(), opts['session'], enqueue=opts['apply'])
            totals['pending'] = sum(x.fresh for b in batches for x in b)
            # Keep capacity for recent arrivals and the oldest outstanding work.
            # Rotate failures behind work that has not had a chance to run.
            limit = opts['limit']
            attempts = dict(DialogWork.objects.exclude(error='').values_list('turn', 'attempted'))

            def priority(batch):
                t = next(x.turns[0] for x in batch if x.fresh)
                return attempts.get(t.id, t.stamp)

            if len(batches) > limit:
                oldest = min(batches, key=priority)
                batches.remove(oldest)
                batches.sort(key=lambda b: next(x.turns[0].id for x in b if x.fresh) in attempts)
                batches = batches[:limit-1] + [oldest]
            for batch in batches[:limit]:
                try:
                    packet = curator.pack(batch)
                    totals['characters'] += len(packet.prompt) + len(curator.INSTRUCTIONS)
                    if not (opts['apply'] or opts['dry_run']):
                        continue
                    totals['calls'] += 1
                    totals['retries'] += int(packet.retry)
                    result, tokens_in, tokens_out = curator.review(packet)
                    totals.update(input_tokens=tokens_in, cached_tokens=packet.cached_tokens, output_tokens=tokens_out)
                    totals.update(curator.apply(packet, result, dry_run=opts['dry_run']))
                except Exception as exc:
                    failed += 1
                    if isinstance(exc, curator.ModelError):
                        totals.update(exc.tokens)
                    if opts['apply']:
                        curator.failed(batch, exc)
                    self.record_error(exc)
                    if totals['calls'] and not (totals['input_tokens'] or totals['cached_tokens']):
                        break
        except Exception as exc:
            self.record_error(exc)
            failed += 1
        if opts['apply']:
            DialogRun.objects.create(stamp=time.time(), counts=dict(totals, failures=failed))
        self.stdout.write(json.dumps(dict(totals, failures=failed)))
        if failed:
            raise CommandError('Dialog review incomplete. Failed batches remain pending.')

    @staticmethod
    def record_error(exc):
        # SDK and database exceptions may contain personal data.
        AppLog.objects.create(source='curate_dialog', timestamp=timezone.now(),
            level=logging.ERROR, levelname='ERROR', message=f'Dialog review failed ({type(exc).__name__})')
