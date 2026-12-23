"""Store the tags written in the text of every diary entry (docs/diary.md).

Saving an entry does this by itself; the command covers entries last saved before that. It adds tags and removes
none, changes no entry's text or time, and can be run again.
"""
from django.core.management.base import BaseCommand

from tjai_app import diary_tags


class Command(BaseCommand):
    help = 'Store the tags written in the text of every diary entry.'

    def handle(self, *args, **options):
        scanned = 0
        for entry in diary_tags.diary_entries().order_by('eid').iterator(chunk_size=200):
            scanned += 1
            added, _ = diary_tags.sync(entry, entry.content)
            if added:
                self.stdout.write(f'{entry.eid}  ' + ' '.join(f':{name}' for name in sorted(added)))
        self.stdout.write(f'{scanned} diary entries scanned')
