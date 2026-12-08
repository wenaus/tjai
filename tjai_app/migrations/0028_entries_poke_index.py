from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

# Partial index over the Poke records: memory entries carrying data.poke.
# Its condition is the filter of poke._query() (tjai_app/poke.py), which
# every Poke read goes through, so the planner can prove the index covers
# them. Capcom's feed poll counts the items needing attention every 20 s;
# without the index each count scanned the whole entries table, and a
# table past a quarter of shared_buffers is scanned outside the buffer
# cache (docs/server.md, Database), so each poll read it from disk.


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0027_oauth'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='entry',
            index=models.Index(
                fields=['timestamp_created'],
                name='idx_entries_poke',
                condition=models.Q(
                    kind='memory',
                    deleted_at__isnull=True,
                    data__poke__isnull=False,
                ),
            ),
        ),
    ]
