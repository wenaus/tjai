from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
import django.db.models.fields.json

# Every query of the dashboard's dialog view (its page, status counts, day
# counts, turn counts, client and model lists) excludes the TeamComms copies
# that a projection supersedes. Finding those few thousand copies read the
# whole entries table (61,000 blocks) once per query (docs/server.md, Database).


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0030_entries_assessments_index'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                django.db.models.fields.json.KeyTransform('message_id', 'data'),
                condition=models.Q(('data__peer_source', 'teamcomms')),
                name='idx_entries_teamcomms_copies',
            ),
        ),
    ]
