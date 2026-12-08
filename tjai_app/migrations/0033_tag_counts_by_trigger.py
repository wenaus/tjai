from django.db import migrations

# Tag counts kept by the database as entries and tags change (docs/server.md,
# Tag counts). tag_context_counts holds, per tag and context ('' for none),
# how many counted entries carry the tag: an entry is counted while it is
# neither deleted nor archived. Triggers on tags and entries add and take
# away one as a tag is added or removed, or as its entry is deleted,
# restored, archived, unarchived or moved to another context, so every
# writer is covered, the machines' sync and raw SQL included. tag_stats is a
# view over those counts; it was a table rebuilt from the whole tags and
# entries join after changes, 41,000 blocks a rebuild.
#
# A tag trigger takes a share lock on its entry, so it waits for a change to
# that entry in flight and reads it as committed: a tag added while its entry
# is archived is counted once, either way. The entry trigger visits its tags
# in name order, so two entries changing at once take the counters in the
# same order.
#
# tag_counts_recount() rebuilds the counts from the tables under a share
# lock; the migration fills them with it.

FORWARD = r"""
CREATE TABLE tag_context_counts (
    tag_name varchar(255) NOT NULL,
    context varchar(255) NOT NULL,
    n integer NOT NULL,
    PRIMARY KEY (tag_name, context)
);

CREATE FUNCTION tag_count_add(p_tag varchar, p_context varchar, p_delta integer) RETURNS void
LANGUAGE sql AS $$
    INSERT INTO tag_context_counts (tag_name, context, n) VALUES (p_tag, COALESCE(p_context, ''), p_delta)
    ON CONFLICT (tag_name, context) DO UPDATE SET n = tag_context_counts.n + EXCLUDED.n
$$;

CREATE FUNCTION tags_count_update() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    ctx varchar;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        SELECT e.context INTO ctx FROM entries e
         WHERE e.id = OLD.entry_id AND e.deleted_at IS NULL AND COALESCE(e.status, '') <> 'archive'
           FOR SHARE;
        IF FOUND THEN
            PERFORM tag_count_add(OLD.tag_name, ctx, -1);
        END IF;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        SELECT e.context INTO ctx FROM entries e
         WHERE e.id = NEW.entry_id AND e.deleted_at IS NULL AND COALESCE(e.status, '') <> 'archive'
           FOR SHARE;
        IF FOUND THEN
            PERFORM tag_count_add(NEW.tag_name, ctx, 1);
        END IF;
    END IF;
    RETURN NULL;
END
$$;

CREATE FUNCTION entries_tag_count_update() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    was boolean := OLD.deleted_at IS NULL AND COALESCE(OLD.status, '') <> 'archive';
    counted boolean := false;
    t record;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        counted := NEW.deleted_at IS NULL AND COALESCE(NEW.status, '') <> 'archive';
        IF was = counted AND (NOT was OR OLD.context IS NOT DISTINCT FROM NEW.context) THEN
            RETURN NULL;
        END IF;
    END IF;
    FOR t IN SELECT tag_name FROM tags WHERE entry_id = OLD.id ORDER BY tag_name LOOP
        IF was THEN
            PERFORM tag_count_add(t.tag_name, OLD.context, -1);
        END IF;
        IF counted THEN
            PERFORM tag_count_add(t.tag_name, NEW.context, 1);
        END IF;
    END LOOP;
    RETURN NULL;
END
$$;

CREATE FUNCTION tag_counts_recount() RETURNS void
LANGUAGE sql AS $$
    LOCK TABLE tags, entries IN SHARE MODE;
    DELETE FROM tag_context_counts;
    INSERT INTO tag_context_counts (tag_name, context, n)
    SELECT t.tag_name, COALESCE(e.context, ''), count(*)
      FROM tags t JOIN entries e ON e.id = t.entry_id
     WHERE e.deleted_at IS NULL AND COALESCE(e.status, '') <> 'archive'
     GROUP BY 1, 2;
$$;

CREATE TRIGGER tags_count
    AFTER INSERT OR DELETE OR UPDATE OF tag_name, entry_id ON tags
    FOR EACH ROW EXECUTE FUNCTION tags_count_update();

CREATE TRIGGER entries_tag_count
    AFTER UPDATE OF deleted_at, status, context OR DELETE ON entries
    FOR EACH ROW EXECUTE FUNCTION entries_tag_count_update();

SELECT tag_counts_recount();

DROP TABLE tag_stats;

CREATE VIEW tag_stats AS
SELECT tag_name,
       sum(n)::integer AS entry_count,
       (count(*) = 1 AND min(context) <> '') AS is_context_only,
       CASE WHEN count(*) = 1 AND min(context) <> '' THEN min(context) END AS only_context
  FROM tag_context_counts
 WHERE n > 0
 GROUP BY tag_name;
"""

REVERSE = r"""
CREATE TABLE tag_stats_rebuilt AS
SELECT tag_name, entry_count, is_context_only, only_context,
       EXTRACT(EPOCH FROM now())::double precision AS updated_at
  FROM tag_stats;
DROP VIEW tag_stats;
ALTER TABLE tag_stats_rebuilt RENAME TO tag_stats;
ALTER TABLE tag_stats ALTER COLUMN entry_count SET NOT NULL,
                      ALTER COLUMN is_context_only SET NOT NULL,
                      ALTER COLUMN updated_at SET NOT NULL,
                      ADD PRIMARY KEY (tag_name);
DROP TRIGGER entries_tag_count ON entries;
DROP TRIGGER tags_count ON tags;
DROP FUNCTION tag_counts_recount();
DROP FUNCTION entries_tag_count_update();
DROP FUNCTION tags_count_update();
DROP FUNCTION tag_count_add(varchar, varchar, integer);
DROP TABLE tag_context_counts;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('tjai_app', '0032_entries_assessment_ids_index'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunSQL(FORWARD, reverse_sql=REVERSE)],
            state_operations=[
                migrations.RemoveField(model_name='tagstats', name='updated_at'),
                migrations.AlterModelOptions(name='tagstats', options={'managed': False}),
            ],
        ),
    ]
