from django.db import migrations, models

# Which entries the dialog view shows, marked on the entry (docs/server.md,
# Dialog mark). entries.in_dialog is true for an entry that carries a dialog
# tag (ccdialog, teamcomms-dialog, shared-dialog), is no peer echo, and is no
# TeamComms transcript copy of a message a broker projection shows (an entry
# tagged teamcomms-dialog; one archived or trashed still supersedes its
# copies). The dialog statements computed this from the tags and each entry's
# data: a filtered or paged-back listing visited a row of every entry, and
# each statement read the data of every copy and projection (25,600 blocks).
#
# entry_in_dialog() is the rule. A trigger before an entry is written sets the
# mark from it, whatever the writer sent, so the mark follows the entry's data
# and Django's saves cannot carry a stale value. A trigger after a dialog tag
# is added, removed or changed sets its entry's mark again and, for a
# projection's tag, the marks of the entries carrying its message; a
# projection's message never changes after it is written. That trigger sorts
# before tags_count (migration 0033), so it takes the entry's row lock before
# tags_count's share lock, and two tag writes on one entry queue rather than
# deadlock.
#
# Two steps, each its own transaction and each safe to run again. The first
# adds the column true, which writes no row, with the rule and the triggers:
# catalog changes only, so it holds the table's exclusive lock for moments.
# The second marks false the entries the view does not show, under row locks,
# so the service reads and writes meanwhile; the triggers mark every entry
# written from the first step on. The deploy reloads the service onto code
# that reads the mark after both. entries_in_dialog_refresh() sets every mark
# from the rule again.

DIALOG_TAGS = "('ccdialog', 'teamcomms-dialog', 'shared-dialog')"

SCHEMA = rf"""
ALTER TABLE entries ADD COLUMN IF NOT EXISTS in_dialog boolean NOT NULL DEFAULT true;
ALTER TABLE entries ALTER COLUMN in_dialog SET DEFAULT false;

CREATE OR REPLACE FUNCTION entry_in_dialog(p_id varchar, p_data jsonb) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM tags t WHERE t.entry_id = p_id AND t.tag_name IN {DIALOG_TAGS})
       AND (p_data -> 'role') IS DISTINCT FROM '"peer_echo"'::jsonb
       AND NOT COALESCE((p_data -> 'peer_source') = '"teamcomms"'::jsonb
           AND (p_data -> 'dialog_projection') IS DISTINCT FROM '"teamcomms"'::jsonb
           AND EXISTS (SELECT 1 FROM entries p
                         JOIN tags t ON t.entry_id = p.id AND t.tag_name = 'teamcomms-dialog'
                        WHERE (p.data -> 'peer_source') = '"teamcomms"'::jsonb
                          AND (p.data -> 'message_id') = (p_data -> 'message_id')), false)
$$;

CREATE OR REPLACE FUNCTION entries_in_dialog_mark() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.in_dialog := entry_in_dialog(NEW.id, NEW.data);
    RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION in_dialog_retag(p_entry varchar, p_tag varchar) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    msg jsonb;
BEGIN
    IF p_tag NOT IN {DIALOG_TAGS} THEN
        RETURN;
    END IF;
    UPDATE entries SET in_dialog = entry_in_dialog(id, data)
     WHERE id = p_entry AND in_dialog IS DISTINCT FROM entry_in_dialog(id, data);
    IF p_tag = 'teamcomms-dialog' THEN
        SELECT data -> 'message_id' INTO msg FROM entries
         WHERE id = p_entry AND (data -> 'peer_source') = '"teamcomms"'::jsonb;
        IF msg IS NOT NULL THEN
            UPDATE entries SET in_dialog = entry_in_dialog(id, data)
             WHERE (data -> 'peer_source') = '"teamcomms"'::jsonb AND (data -> 'message_id') = msg
               AND id <> p_entry AND in_dialog IS DISTINCT FROM entry_in_dialog(id, data);
        END IF;
    END IF;
END
$$;

CREATE OR REPLACE FUNCTION tags_in_dialog_mark() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM in_dialog_retag(OLD.entry_id, OLD.tag_name);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        PERFORM in_dialog_retag(NEW.entry_id, NEW.tag_name);
    END IF;
    RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION entries_in_dialog_refresh() RETURNS integer
LANGUAGE sql AS $$
    WITH changed AS (
        UPDATE entries SET in_dialog = entry_in_dialog(id, data)
         WHERE in_dialog IS DISTINCT FROM entry_in_dialog(id, data)
        RETURNING 1)
    SELECT count(*)::integer FROM changed;
$$;

CREATE OR REPLACE TRIGGER entries_in_dialog
    BEFORE INSERT OR UPDATE OF data, in_dialog ON entries
    FOR EACH ROW EXECUTE FUNCTION entries_in_dialog_mark();

CREATE OR REPLACE TRIGGER tags_a_dialog_mark
    AFTER INSERT OR DELETE OR UPDATE OF tag_name, entry_id ON tags
    FOR EACH ROW EXECUTE FUNCTION tags_in_dialog_mark();
"""

FILL = rf"""
UPDATE entries e SET in_dialog = false
 WHERE e.in_dialog
   AND (NOT EXISTS (SELECT 1 FROM tags t WHERE t.entry_id = e.id AND t.tag_name IN {DIALOG_TAGS})
        OR (e.data -> 'role') = '"peer_echo"'::jsonb
        OR ((e.data -> 'peer_source') = '"teamcomms"'::jsonb
            AND (e.data -> 'dialog_projection') IS DISTINCT FROM '"teamcomms"'::jsonb
            AND (e.data -> 'message_id') IN (
                SELECT p.data -> 'message_id' FROM entries p
                  JOIN tags t ON t.entry_id = p.id AND t.tag_name = 'teamcomms-dialog'
                 WHERE (p.data -> 'peer_source') = '"teamcomms"'::jsonb)));
"""

REVERSE = r"""
DROP TRIGGER IF EXISTS tags_a_dialog_mark ON tags;
DROP TRIGGER IF EXISTS entries_in_dialog ON entries;
DROP FUNCTION IF EXISTS entries_in_dialog_refresh();
DROP FUNCTION IF EXISTS tags_in_dialog_mark();
DROP FUNCTION IF EXISTS in_dialog_retag(varchar, varchar);
DROP FUNCTION IF EXISTS entries_in_dialog_mark();
DROP FUNCTION IF EXISTS entry_in_dialog(varchar, jsonb);
ALTER TABLE entries DROP COLUMN IF EXISTS in_dialog;
"""


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tjai_app', '0033_tag_counts_by_trigger'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(SCHEMA, reverse_sql=REVERSE),
                migrations.RunSQL(FILL, reverse_sql=migrations.RunSQL.noop),
            ],
            state_operations=[
                migrations.AddField(
                    model_name='entry',
                    name='in_dialog',
                    field=models.BooleanField(default=False, editable=False),
                ),
            ],
        ),
    ]
