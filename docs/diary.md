# Diary

A diary entry is a journal entry in context `diary` with entry_id
`diary-YYYY-MM-DD`, one per day. `/tjai/diary/` lists the days, newest first,
and loads older ones on scrolling. Line breaks in diary text are described in
[Markdown Rendering](rendering.md#diary-newlines).

## Tags

A tag is written in the text as `:tag`: a colon at the start of a line or
after white space, then a letter and at least one more letter, digit, `-` or
`_`. Web addresses, times and `:D` do not match.

Diary tags are rows of the `tags` table, like those of any other entry, so the
dashboard's tag and context filters and its tag counts include them.

Each save of a diary entry brings its stored tags in line with its text:

- a tag in the new text is added;
- a tag that was in the old text and is not in the new text is removed;
- any other tag, set by hand in the editor's tags field, is kept.

The rule is in `tjai_app/diary_tags.py`. The entry save signal applies it
(`tjai_app/signals.py`), which covers the editor, autosave, MCP edits and
version restores. The editor's save also applies it to the tags field it
receives, and returns the resulting tags. The editor then updates the field,
keeping any change to it that is not saved yet.

On other entries, autosave follows the text in the same way and keeps the tags
set in the tags field. Save sets their tags to those in the field.

`manage.py diary_tags_scan` stores the tags of entries last saved before the
rule existed. It adds tags only and can be run again.

## Tag filter

Each day's header line shows the entry's tags after its date. Each links to the
days carrying that tag.

The top of the diary page lists the tags on diary entries, each with its
number of days. `fromai`, which marks an entry's writer, is left out. A tag
links to `/tjai/diary/?tag=<tag>`: the entries carrying it from all dates,
newest first, each followed by the lines of its text that contain the tag. A
tagged line inside a list is shown under the items it is nested in, from the
outermost down; other items beside it are left out. An entry tagged only in the
tags field is listed without lines. The selected tag links back to the whole
diary.
