import logging

from .comms_models import LLMDelivery, LLMMessage, LLMSession  # noqa: F401
from .oauth_models import OAuthClient, OAuthGrant, OAuthToken  # noqa: F401

from django.contrib.postgres.search import SearchVectorField
from django.db import connection, models, transaction
from django.db.models import Max
from django.db.models.fields.json import KeyTransform


class Context(models.Model):
    """Project or topic context for grouping entries."""
    name = models.CharField(max_length=255, primary_key=True)
    title = models.CharField(max_length=255, blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    timestamp_created = models.FloatField()
    timestamp_modified = models.FloatField()
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'contexts'


# The dialog view's entries that are not deleted: the condition of its indexes.
DIALOG_SHOWN = models.Q(in_dialog=True, deleted_at__isnull=True)


class Entry(models.Model):
    """Main entries table - memories, todos, bookmarks, journal, profile, ai guidelines."""
    id = models.CharField(max_length=36, primary_key=True)  # UUID
    parent = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='children', db_column='parent_id'
    )
    content = models.TextField()
    kind = models.CharField(max_length=50)  # memory, bookmark, todo, journal, profile, ai, list
    timestamp_created = models.FloatField()
    timestamp_modified = models.FloatField()
    context = models.ForeignKey(
        Context, on_delete=models.SET_NULL, null=True, blank=True,
        db_column='context', to_field='name'
    )
    is_dirty = models.IntegerField(default=1)
    deleted_at = models.FloatField(null=True, blank=True)  # Soft delete
    name = models.CharField(max_length=255, null=True, blank=True)  # Optional unique name
    priority = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=50, null=True, blank=True)
    data = models.JSONField(null=True, blank=True)  # Extensible metadata
    mmdd = models.IntegerField(null=True, blank=True, db_index=True)  # Annual event month-day (e.g. 315 = March 15)
    search_vector = SearchVectorField(null=True)  # Full-text search index
    # Whether the dialog view shows the entry: set by the database from its tags and data
    # (migration 0034, docs/server.md § Dialog mark), whatever a writer sends.
    in_dialog = models.BooleanField(default=False, editable=False)

    class Meta:
        db_table = 'entries'
        indexes = [
            models.Index(fields=['search_vector'], name='entries_search_gin'),
            models.Index(
                KeyTransform('entry_id', 'data'),
                name='idx_entries_data_entryid',
            ),
            models.Index(
                KeyTransform('event_date', 'data'),
                name='idx_entries_journal_event',
                condition=models.Q(
                    kind='journal',
                    deleted_at__isnull=True,
                    mmdd__isnull=True,
                ),
            ),
            models.Index(
                KeyTransform('hostname', 'data'),
                models.F('timestamp_created'),
                name='idx_entries_dialog_host_ts',
                condition=models.Q(deleted_at__isnull=True),
            ),
            models.Index(
                KeyTransform('worker_target', 'data'),
                models.F('timestamp_modified'),
                name='idx_entries_worker_target',
                condition=models.Q(
                    status='active',
                    deleted_at__isnull=True,
                ),
            ),
            models.Index(
                fields=['kind', 'status', 'context'],
                name='idx_entries_dash_facets',
                condition=models.Q(deleted_at__isnull=True),
            ),
            models.Index(
                KeyTransform('worker_claimed_by', 'data'),
                name='idx_entries_worker_claimed',
                condition=models.Q(deleted_at__isnull=True),
            ),
            # The TeamComms copies (a few thousand), by message: every query of
            # the dashboard's dialog view excludes the copies a projection
            # supersedes (dialog_people.dialog_population), and without this
            # each one read the whole entries table to find them.
            models.Index(
                KeyTransform('message_id', 'data'),
                name='idx_entries_teamcomms_copies',
                condition=models.Q(data__peer_source='teamcomms'),
            ),
            # The assessments (a few hundred), in date order: the Assessment
            # page's list of dates (polled every 15 s), its dashboard and the
            # endpoint list each find them by their entry_id prefix.
            models.Index(
                KeyTransform('date', 'data'),
                name='idx_entries_assessment_ids',
                condition=models.Q(kind='memory', deleted_at__isnull=True,
                                   data__entry_id__startswith='assessment-'),
            ),
            # The Poke records: the few memory entries carrying data.poke.
            # The condition is poke._query()'s filter, so every Poke read
            # is an index read; Capcom's feed poll counts them every 20 s.
            models.Index(
                fields=['timestamp_created'],
                name='idx_entries_poke',
                condition=models.Q(
                    kind='memory',
                    deleted_at__isnull=True,
                    data__poke__isnull=False,
                ),
            ),
            # The few deleted entries: the health collector counts them every
            # 30 min, and without this the count is a scan of the whole table.
            models.Index(
                fields=['timestamp_modified'],
                name='idx_entries_deleted',
                condition=models.Q(deleted_at__isnull=False),
            ),
            # The dialog view's entries (migration 0034), newest first, with
            # what its counts read, so the per-day and status counts read the
            # index alone; and by each of its filters (people: the few entries
            # carrying a people map), so a filtered page walks only those.
            models.Index(
                fields=['timestamp_modified'], include=['id', 'status'],
                name='idx_entries_dialog_mod', condition=DIALOG_SHOWN,
            ),
            models.Index(
                KeyTransform('client', 'data'), models.F('timestamp_modified'),
                name='idx_entries_dialog_client', condition=DIALOG_SHOWN,
            ),
            models.Index(
                KeyTransform('model', 'data'), models.F('timestamp_modified'),
                name='idx_entries_dialog_model', condition=DIALOG_SHOWN,
            ),
            models.Index(
                KeyTransform('hostname', 'data'), models.F('timestamp_modified'),
                name='idx_entries_dialog_machine', condition=DIALOG_SHOWN,
            ),
            models.Index(fields=['timestamp_created', 'id'],
                         name='idx_dialog_turn_time', condition=DIALOG_SHOWN),
            models.Index(KeyTransform('session_id', 'data'), models.F('timestamp_created'), models.F('id'),
                         name='idx_dialog_session_time', condition=DIALOG_SHOWN),
            models.Index(
                fields=['timestamp_modified'], name='idx_entries_dialog_people',
                condition=DIALOG_SHOWN & models.Q(data__has_key='dialog_people'),
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['context', 'name'],
                name='unique_context_name',
                condition=models.Q(name__isnull=False)
            )
        ]


class Tag(models.Model):
    """Tags for entries (many-to-many)."""
    tag_name = models.CharField(max_length=255)
    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE,
        related_name='tags', db_column='entry_id'
    )

    class Meta:
        db_table = 'tags'
        constraints = [
            models.UniqueConstraint(fields=['tag_name', 'entry'], name='unique_tag_entry')
        ]
        indexes = [
            models.Index(fields=['tag_name'], name='idx_tags_tag_name')
        ]


class SubNote(models.Model):
    """Sub-notes attached to entries."""
    id = models.CharField(max_length=36, primary_key=True)  # UUID
    parent = models.ForeignKey(
        Entry, on_delete=models.CASCADE,
        related_name='sub_notes', db_column='parent_id'
    )
    content = models.TextField()
    timestamp_created = models.FloatField()
    data = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = 'sub_notes'


class KozyChat(models.Model):
    """KozyKorner chat messages — persistent family chat alongside video."""
    id = models.AutoField(primary_key=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    sender = models.CharField(max_length=50)  # Torre, Mom, Jarvis, etc.
    content = models.TextField()

    class Meta:
        db_table = 'kozy_chat'
        ordering = ['timestamp']


class Relation(models.Model):
    """Relations between entries — the edges of the goal/knowledge graph."""
    id = models.CharField(max_length=36, primary_key=True)  # UUID
    entry1 = models.ForeignKey(
        Entry, on_delete=models.CASCADE,
        related_name='relations_as_entry1', db_column='entry1_id'
    )
    entry2 = models.ForeignKey(
        Entry, on_delete=models.CASCADE,
        related_name='relations_as_entry2', db_column='entry2_id'
    )
    relation_type = models.CharField(max_length=255)
    data = models.JSONField(null=True, blank=True)
    timestamp_created = models.FloatField()
    timestamp_modified = models.FloatField()

    class Meta:
        db_table = 'relations'
        constraints = [
            models.UniqueConstraint(
                fields=['entry1', 'entry2'],
                name='unique_relation_pair'
            ),
            models.CheckConstraint(
                condition=~models.Q(entry1=models.F('entry2')),
                name='no_self_relation'
            ),
        ]
        indexes = [
            models.Index(fields=['entry1'], name='idx_relations_entry1'),
            models.Index(fields=['entry2'], name='idx_relations_entry2'),
        ]


class SyncMetadata(models.Model):
    """Sync state tracking."""
    key = models.CharField(max_length=255, primary_key=True)
    value = models.TextField()
    timestamp_updated = models.FloatField()

    class Meta:
        db_table = 'sync_metadata'


class Machine(models.Model):
    """Track client machines for sync."""
    machine_id = models.CharField(max_length=255, primary_key=True)
    hostname = models.CharField(max_length=255, null=True, blank=True)
    ip_address = models.CharField(max_length=45, null=True, blank=True)
    last_sync = models.FloatField(null=True, blank=True)
    timestamp_created = models.FloatField()
    is_active = models.IntegerField(default=1)

    class Meta:
        db_table = 'machines'


class TagStats(models.Model):
    """Per-tag counts of the entries neither deleted nor archived: a database view over tag_context_counts, which
    triggers on tags and entries keep current (migration 0033; docs/server.md, Tag counts)."""
    tag_name = models.CharField(max_length=255, primary_key=True)
    entry_count = models.IntegerField(default=0)
    is_context_only = models.BooleanField(default=False)
    only_context = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'tag_stats'


class AppLog(models.Model):
    """Application log entries, stored in DB for dashboard visibility."""
    LEVEL_CHOICES = [
        (logging.CRITICAL, 'CRITICAL'),
        (logging.ERROR, 'ERROR'),
        (logging.WARNING, 'WARNING'),
        (logging.INFO, 'INFO'),
        (logging.DEBUG, 'DEBUG'),
    ]
    source = models.CharField(max_length=100, db_index=True)
    timestamp = models.DateTimeField(db_index=True)
    level = models.IntegerField(choices=LEVEL_CHOICES, default=logging.INFO, db_index=True)
    levelname = models.CharField(max_length=50)
    message = models.TextField()
    extra_data = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = 'applog'
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['timestamp', 'source']),
        ]


class RssItem(models.Model):
    """RSS feed items — ephemeral until user acts on them."""
    guid = models.TextField(primary_key=True)  # feed guid or url hash
    feed_url = models.TextField()
    source = models.TextField()       # feed title
    category = models.TextField(default='uncategorized')
    title = models.TextField()
    url = models.TextField()          # article link
    precis = models.TextField(default='')
    published = models.DateTimeField(null=True)
    fetched = models.DateTimeField()
    read = models.BooleanField(default=False, db_index=True)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'rss_items'
        indexes = [
            models.Index(fields=['read', 'category', 'source']),
            # The fetcher's duplicate check looks each fetched item up by
            # source and title (scripts/fetch_rss.py).
            models.Index(fields=['source', 'title'], name='idx_rss_source_title'),
        ]


class Notice(models.Model):
    """Capcom notice feed rows — high-volume, outside the entry system (docs/capcom.md)."""
    timestamp = models.DateTimeField(db_index=True)  # last update
    first_seen = models.DateTimeField()
    source = models.TextField()       # registry key of the emitting system or collector
    severity = models.TextField(default='info')  # info | warning | alarm
    title = models.TextField()
    url = models.TextField(default='')
    was_read = models.BooleanField(default=False, db_index=True)
    archived = models.BooleanField(default=False, db_index=True)
    dedup_key = models.TextField(default='', db_index=True)
    count = models.IntegerField(default=1)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'capcom_notices'
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['archived', 'was_read']),
            models.Index(fields=['source', '-timestamp']),
        ]


class BoardComment(models.Model):
    """Private comments and local copies of comments on shared board items."""
    id = models.UUIDField(primary_key=True)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE)
    author_id = models.CharField(max_length=64)
    author = models.TextField()
    timestamp = models.DateTimeField()
    version = models.PositiveIntegerField()
    content = models.TextField()
    tc_revision = models.PositiveIntegerField(null=True)
    removed = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=['entry', '-timestamp'], name='board_comment_time')]


class TeamBoardRevision(models.Model):
    """Read-only TC snapshots. Personal EntryVersion numbers are unrelated."""
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    author = models.TextField()
    timestamp = models.DateTimeField()
    restored = models.BooleanField()
    labels = models.JSONField(default=dict)
    # Null records a non-board revision without importing its text.
    title = models.TextField(null=True)
    content = models.TextField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['entry', 'number'], name='unique_tc_board_revision'),
        ]


class EntryVersion(models.Model):
    """Revision history for entries — snapshots previous state before each save."""
    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE,
        related_name='versions', db_column='entry_id'
    )
    version_num = models.IntegerField(default=0)  # immutable: v1, v2, v3...
    content = models.TextField()
    data = models.JSONField(null=True, blank=True)
    changed_by = models.CharField(max_length=100, default='unknown')
    timestamp = models.FloatField()  # when the snapshot was taken

    class Meta:
        db_table = 'entry_versions'
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['entry', '-timestamp'], name='idx_entryver_entry_ts'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['entry', 'version_num'],
                name='unique_entry_version_num',
            ),
        ]


def create_entry_version(entry, changed_by='unknown'):
    """Create the next version while serializing allocation per entry."""
    import time as _time

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [str(entry.pk)],
            )
        max_num = (
            EntryVersion.objects.filter(entry_id=entry.pk)
            .aggregate(Max('version_num'))['version_num__max']
            or 0
        )
        return EntryVersion.objects.create(
            entry_id=entry.pk,
            version_num=max_num + 1,
            content=entry.content,
            data=entry.data,
            changed_by=changed_by,
            timestamp=_time.time(),
        )


def snapshot_entry(entry, changed_by='unknown'):
    """Snapshot an entry's current state into the version history.
    Call before any operation that modifies or deletes content."""
    return create_entry_version(entry, changed_by)


class SysConfig(models.Model):
    """System-wide configuration parameters (server-authoritative)."""
    key = models.CharField(max_length=255, primary_key=True)
    value = models.TextField()
    description = models.TextField(null=True, blank=True)
    timestamp_modified = models.FloatField()

    class Meta:
        db_table = 'sysconfig'


class WrangleWorker(models.Model):
    """Read model over the wrangle-ai worker table (docs/wrangler.md).

    The table is created by migration 0023 with the DDL from wrangle-ai's
    postgres reference (defaults live in the database because PgBullpen inserts
    outside the ORM); unmanaged here — PgBullpen owns the writes, this model
    gives the UI the work history.
    """
    id = models.TextField(primary_key=True)
    type = models.TextField()
    payload = models.JSONField(default=dict)
    status = models.TextField(default='pending')
    result = models.JSONField(null=True, blank=True)
    error = models.TextField(null=True, blank=True)
    attempts = models.IntegerField(default=0)
    claimed_by = models.TextField(null=True, blank=True)
    claimed_pid = models.IntegerField(null=True, blank=True)
    doer_pid = models.IntegerField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'wrangle_workers'


class DialogWork(models.Model):
    """Unfinished review. The prompt plus the transcript remain the source of truth."""
    turn = models.CharField(max_length=36, primary_key=True)
    stamp = models.FloatField(db_index=True)
    signature = models.CharField(max_length=64)
    progress = models.JSONField(default=dict)
    error = models.CharField(max_length=100, blank=True, default='')
    attempted = models.FloatField(default=0)


class DialogRun(models.Model):
    """Counts only. No prompt text, labels, or model output."""
    stamp = models.FloatField(db_index=True)
    counts = models.JSONField(default=dict)


class DialogReview(models.Model):
    """One completed review per user exchange. Late replies change its signature."""
    turn = models.CharField(max_length=36, primary_key=True)
    signature = models.CharField(max_length=64)
    reviewed = models.FloatField(db_index=True)
    batch = models.UUIDField()
    additions = models.JSONField(default=dict)


class DialogTurnTag(models.Model):
    """Private Scroll filters. Explicit corrections survive subsequent indexing."""
    turn = models.CharField(max_length=36)
    tag = models.CharField(max_length=16, db_index=True)
    notes = models.TextField(blank=True, default='')
    accepted = models.BooleanField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['turn', 'tag'], name='unique_dialog_turn_tag')]


class DialogTopic(models.Model):
    """Private index for this single-user site, independent of entry tags."""
    parent = models.ForeignKey('self', null=True, blank=True, related_name='children',
                               on_delete=models.SET_NULL)
    name = models.CharField(max_length=80)
    aliases = models.JSONField(default=list)
    discarded = models.BooleanField(default=False)
    automatic = models.BooleanField(default=True)
    changed = models.FloatField()


class DialogAssociation(models.Model):
    topic = models.ForeignKey(DialogTopic, on_delete=models.CASCADE, related_name='links')
    # Imports and purges can use raw SQL. Do not impose a new FK on the entry store.
    turn = models.CharField(max_length=36)
    accepted = models.BooleanField(null=True)
    reason = models.CharField(max_length=120, blank=True)
    artifacts = models.JSONField(default=dict)
    stamp = models.FloatField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['turn', 'topic'], name='unique_turn_topic')]


class DialogInterval(models.Model):
    """A specific piece of work selected for later reading in personal Scroll."""
    first = models.CharField(max_length=36, unique=True)
    title = models.TextField()
    links = models.ManyToManyField(DialogAssociation, related_name='intervals')


class DialogArtifact(models.Model):
    """One deliberately named product per topic and destination."""
    topic = models.ForeignKey(DialogTopic, on_delete=models.CASCADE, related_name='products')
    turn = models.CharField(max_length=36)
    url = models.URLField(max_length=2048)
    title = models.TextField()
    updated = models.FloatField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['topic', 'url'], name='unique_topic_destination')]
