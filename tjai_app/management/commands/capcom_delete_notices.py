"""Delete Capcom notices of one source, optionally narrowed by title prefix.

Lists what matches and deletes nothing unless --apply is given. Notices have
no version history, so a deleted notice is not recoverable; the delete is the
operator's word (docs/capcom.md, Notice model).
"""
import logging

from django.core.management.base import BaseCommand, CommandError

from tjai_app.models import Notice

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'List, and with --apply delete, the Capcom notices of one source.'

    def add_arguments(self, parser):
        parser.add_argument('--source', required=True,
                            help='Exact source key, for example etaverse')
        parser.add_argument('--title-prefix', default='',
                            help='Only notices whose title starts with this text')
        parser.add_argument('--apply', action='store_true',
                            help='Delete the matching notices')

    def handle(self, *args, **options):
        source = options['source']
        prefix = options['title_prefix']
        notices = Notice.objects.filter(source=source)
        if prefix:
            notices = notices.filter(title__startswith=prefix)

        rows = list(notices.order_by('-timestamp')
                    .values_list('id', 'archived', 'count', 'title'))
        for pk, archived, count, title in rows:
            state = 'archived' if archived else 'feed'
            self.stdout.write(f'{pk}  {state}  x{count}  {title[:110]}')

        if not options['apply']:
            self.stdout.write(
                f'{len(rows)} notices match; nothing deleted (--apply deletes).')
            return

        deleted, _ = notices.delete()
        left = notices.count()
        logger.info('capcom: deleted %d notices of source %s, title prefix %r',
                    deleted, source, prefix)
        if left:
            raise CommandError(
                f'Deleted {deleted} notices; {left} still match.')
        self.stdout.write(f'Deleted {deleted} notices; none match now.')
