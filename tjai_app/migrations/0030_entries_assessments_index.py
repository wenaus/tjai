from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
import django.db.models.fields.json

# The Assessment page polls its list of dates every 15 s. The list is the few
# hundred scored assessments, and without an index of its own each poll read
# the whole entries table (58,700 blocks) to find them (docs/server.md, Database).


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0029_scan_indexes_autovacuum'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                django.db.models.fields.json.KeyTransform('date', 'data'),
                condition=models.Q(('data__has_key', 'scores'), ('deleted_at__isnull', True), ('kind', 'memory')),
                name='idx_entries_assessments',
            ),
        ),
    ]
