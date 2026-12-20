from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models
from django.db.models.fields.json import KeyTransform


SHOWN = models.Q(deleted_at__isnull=True, in_dialog=True)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [('tjai_app', '0035_entries_dialog_indexes')]
    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(fields=['timestamp_created', 'id'],
                               name='idx_dialog_turn_time', condition=SHOWN)),
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(KeyTransform('session_id', 'data'), models.F('timestamp_created'), models.F('id'),
                               name='idx_dialog_session_time', condition=SHOWN)),
        migrations.RunSQL('ANALYZE entries', migrations.RunSQL.noop),
    ]
