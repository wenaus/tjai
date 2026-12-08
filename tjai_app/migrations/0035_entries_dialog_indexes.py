import django.db.models.fields.json
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

# The dialog view's indexes over the entries marked in_dialog (migration 0034),
# built concurrently so the service keeps writing entries meanwhile, then
# statistics on the client, model and machine they are keyed by.

DIALOG_SHOWN = models.Q(('deleted_at__isnull', True), ('in_dialog', True))


def _by(key, name):
    return AddIndexConcurrently(
        model_name='entry',
        index=models.Index(
            django.db.models.fields.json.KeyTransform(key, 'data'), models.F('timestamp_modified'),
            condition=DIALOG_SHOWN, name=name,
        ),
    )


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0034_entries_in_dialog'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                condition=DIALOG_SHOWN, fields=['timestamp_modified'], include=('id', 'status'),
                name='idx_entries_dialog_mod',
            ),
        ),
        _by('client', 'idx_entries_dialog_client'),
        _by('model', 'idx_entries_dialog_model'),
        _by('hostname', 'idx_entries_dialog_machine'),
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                condition=DIALOG_SHOWN & models.Q(('data__has_key', 'dialog_people')),
                fields=['timestamp_modified'], name='idx_entries_dialog_people',
            ),
        ),
        migrations.RunSQL('ANALYZE entries;', migrations.RunSQL.noop),
    ]
