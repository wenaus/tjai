"""Bounded review of new exchanges for personal Scroll."""
from collections import Counter
import json
import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from tjai_app import dialog_curation as curator
from tjai_app.models import AppLog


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
        if not 1 <= opts['days'] <= 31 or not 1 <= opts['limit'] <= 20:
            raise CommandError('Choose 1–31 days and 1–20 calls.')
        totals = Counter(calls=0)
        failed = 0
        try:
            batches = curator.pending(opts['days'], time.time(), opts['session'])
            totals['pending'] = sum(x.fresh for b in batches for x in b)
            # Reserve one slot for older work. Rotate it so a malformed batch
            # cannot keep all later batches waiting behind the same failure.
            limit = opts['limit']
            if limit > 1 and len(batches) > limit:
                older = batches[limit-1:]
                batches = batches[:limit-1] + [older[int(time.time() // 900) % len(older)]]
            for batch in batches[:limit]:
                try:
                    packet = curator.pack(batch)
                    totals['characters'] += len(packet.prompt) + len(curator.INSTRUCTIONS)
                    if not (opts['apply'] or opts['dry_run']):
                        continue
                    totals['calls'] += 1
                    result, tokens_in, tokens_out = curator.review(packet)
                    totals.update(input_tokens=tokens_in, output_tokens=tokens_out)
                    totals.update(curator.apply(packet, result, dry_run=opts['dry_run']))
                except Exception as exc:
                    failed += 1
                    if isinstance(exc, curator.ModelError):
                        totals.update(exc.tokens)
                    self.record_error(exc)
                    if totals['calls'] and not totals['input_tokens']:
                        break
        except Exception as exc:
            self.record_error(exc)
            failed += 1
        self.stdout.write(json.dumps(dict(totals, failures=failed)))
        if failed:
            raise CommandError('Dialog review incomplete. Failed batches remain pending.')

    @staticmethod
    def record_error(exc):
        # SDK and database exceptions may contain personal data.
        AppLog.objects.create(source='curate_dialog', timestamp=timezone.now(),
            level=logging.ERROR, levelname='ERROR', message=f'Dialog review failed ({type(exc).__name__})')
