from django.contrib.postgres.operations import AddIndexConcurrently, RemoveIndexConcurrently
from django.db import migrations, models
import django.db.models.fields.json

# Every assessment read (the Assessment page's dates, its dashboard, the
# endpoint list) finds the assessments by their entry_id prefix; the
# dashboard's has no scores condition, so 0030's index of the scored ones
# left it reading the whole entries table (docs/server.md, Database). The
# new index is made before the old one goes.


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0031_entries_teamcomms_copies_index'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                django.db.models.fields.json.KeyTransform('date', 'data'),
                condition=models.Q(('data__entry_id__startswith', 'assessment-'), ('deleted_at__isnull', True),
                                   ('kind', 'memory')),
                name='idx_entries_assessment_ids',
            ),
        ),
        RemoveIndexConcurrently(
            model_name='entry',
            name='idx_entries_assessments',
        ),
    ]
