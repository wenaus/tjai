from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

# Recurring queries that scanned whole tables (docs/server.md, Database):
# the health collector's count of deleted entries, and the RSS fetcher's
# duplicate check by source and title, get indexes of their own.
#
# entries and tags are vacuumed at 2% dead rows instead of the default 20%.
# The dashboard's and the health collector's counts are index-only scans of
# idx_entries_dash_facets (kind, status, context), and an index-only scan
# reads the heap for every page the visibility map does not mark all-visible;
# at 20% entries went weeks between vacuums and the planner chose a full scan.

AUTOVACUUM = ('autovacuum_vacuum_scale_factor = 0.02, '
              'autovacuum_vacuum_insert_scale_factor = 0.02, '
              'autovacuum_analyze_scale_factor = 0.02')
RESET = ('autovacuum_vacuum_scale_factor, autovacuum_vacuum_insert_scale_factor, '
         'autovacuum_analyze_scale_factor')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0028_entries_poke_index'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                fields=['timestamp_modified'],
                name='idx_entries_deleted',
                condition=models.Q(deleted_at__isnull=False),
            ),
        ),
        AddIndexConcurrently(
            model_name='rssitem',
            index=models.Index(fields=['source', 'title'], name='idx_rss_source_title'),
        ),
        migrations.RunSQL(
            sql=[f'ALTER TABLE entries SET ({AUTOVACUUM})', f'ALTER TABLE tags SET ({AUTOVACUUM})'],
            reverse_sql=[f'ALTER TABLE entries RESET ({RESET})', f'ALTER TABLE tags RESET ({RESET})'],
        ),
    ]
