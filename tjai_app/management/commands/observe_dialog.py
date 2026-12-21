"""Local private topic discovery for Scroll."""
import json
import logging
import sys

from django.core.management.base import BaseCommand, CommandError

from django.utils import timezone

from tjai_app.models import AppLog
from tjai_app.scroll_topics import observe


class Command(BaseCommand):
    help = 'Index recent personal dialog. Repeating a pass preserves explicit decisions.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=1)
        parser.add_argument('--seed-stdin', action='store_true', help='Read a JSON object of names to aliases.')
        parser.add_argument('--incremental', action='store_true', help='Skip quiet intervals.')
        parser.add_argument('--known-only', action='store_true', help='Leave new subjects to the curator.')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        if not 1 <= options['days'] <= 31:
            raise CommandError("Choose 1–31 days.")
        seed = json.load(sys.stdin) if options['seed_stdin'] else {}
        if not isinstance(seed, dict) or not all(isinstance(v, list) for v in seed.values()):
            raise CommandError("Expected names mapped to lists of aliases.")
        try:
            result = observe(options['days'], seed, options['dry_run'],
                             incremental=options['incremental'] and not seed,
                             discover=not options['known_only'])
        except Exception as error:
            # Database errors may include excerpts of a turn or personal topic.
            message = f'Dialog observation failed ({type(error).__name__})'
            AppLog.objects.create(source='observe_dialog', timestamp=timezone.now(),
                                  level=logging.ERROR, levelname='ERROR', message=message)
            raise CommandError(message) from None
        self.stdout.write(json.dumps(result))
