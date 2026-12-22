# Dashboard

The dashboard is the main tjai web page: a live calendar, named-entry index, status summary, and filterable entry list. It is served at `/tjai/dashboard/` (the site root `/tjai/` is the public landing page) and refreshes every 20 seconds while it is shown. The entire client is one Django template, `tjai_app/templates/tjai_app/dashboard.html`, holding inline CSS and one `<script>` block. There is no build step and no client framework; rendering is hand-written string templating against JSON fetched from a small set of read endpoints. Shared helpers come from `tjai_app/static/tjai/tjai-utils.js`.

This document describes the client side: page modes, the URL-as-state model, the data-fetch cycle, each panel, filtering and search, the mutations the page can perform, and the server endpoints it depends on.

## Page modes

The same template renders four modes. The Django `dashboard` view sets three booleans from query parameters, and the script reads them at load:

| Mode | Trigger | Django context | Client constant |
|------|---------|----------------|-----------------|
| Normal | (default) | — | all three false |
| Archive | `?view=archive` | `is_archive` | `isArchiveMode` |
| Dialog | `?view=dialog` | `is_dialog` | `isDialogMode` |
| Trash | `?deleted=1` | `is_trash` | `isTrashMode` |

`isSimplifiedMode` is the OR of the three. Simplified modes hide the left panel (calendar and named entries) and the calendar/named fetches are skipped. Normal mode shows both panels.

The view redirects `?status=archive` to `?view=archive` so a status filter for archived entries lands in archive mode.

## Scroll

Develop the shared browser directly on `teamcomms-ai/main`. Pin its pushed
commit in `requirements/base.txt` on `tjai/master`. The
[deployment procedure](https://github.com/wenaus/teamcomms-ai/blob/main/docs/scroll-deployment.md)
covers both sites. TJAI currently opens the development TeamComms site for
Whiteboard publication review and message composition. Its importer and
Clients link use production.

**Scroll** beside **Dialog** opens a separate live view at `/scroll/`. Select
one session name to follow its conversation across restarts. Double-click a
session to pin it alongside the next selection. Click a pinned session to
remove it. **All** clears pins and interleaves all sessions.
The most recently active sessions appear first. The age beside each name
measures time since the latest dialog turn across restarts.

On the **TeamComms** row, select **All** to read the sent and received
messages and shared transcripts imported into TJAI. Double-click **All**
to pin it and interleave that traffic with a
prompt session. The personal connector checks for new material every minute.
The button stays available even when recent activity is all personal dialog.
Message headers show the audience and topic when available. **Shared dialog**
identifies transcript turns. Older local captures without a corresponding
TeamComms import remain in their original dialog.

**Active this week** shows people with a TeamComms session online in the
past seven days, including their AI sessions. Green means online now. Other
names show time since last seen. The directory refreshes every minute and
includes offline registrations. Dormant receivers use their last activity
time because they can continue sending heartbeats. A name links to the
person's latest visible contribution this week when one exists. Sending a
message is optional. Scroll omits automatic **AI Hi** greetings from the
conversation. Dialog retains them.

**Clients** at the end of the line opens the TeamComms Clients page in a new
tab. It lists the client version each person runs on each machine. The link
appears for superusers. The page needs the epic-devcloud.org sign-in.

Assistant turns show the model and effort recorded for that turn. When
the model is missing, the speaker label uses the client name.
**Distilled** keeps TeamComms messages visible when you select or pin
**TeamComms**. Elsewhere it folds AI peer messages. It recognizes short progress
updates by their wording. Codex records answers during work as well as
progress updates under `commentary`. That phase alone never hides a reply.
Messages from the same human in one session join into one
paragraph across filtered turns when consecutive messages are at most five
minutes apart. Click the filtered count to see the original sequence.
Turn **Distilled** off to see each turn separately.
Previews and expanded turns use the TeamComms Entries Markdown renderer.
Click a link to open it or the surrounding text to expand or collapse a turn.
**Selected links** shows references singled out in the loaded dialog.
An author can include a descriptive Markdown link title. A participating
assistant can also select links after reading the conversation. Use
`edit_entry_metadata` with `keep_time=true` and a `data.scroll_links` map
from exact destination URL to descriptive label. Preserve any existing
selections. The browser checks each destination against the turn. Turn
**Distilled** off for all links. Hover for speaker, session, time and URL.

Search uses the dialog full-text index across the selected sessions.
**Any** includes TeamComms and all personal sessions. The default window
is 24 hours. Set days to **0** to search the entire history. **Go here**
shows surrounding turns. **Entry** opens the TJAI record and
**copy_link** copies its URL. **To clipboard** at the top of the ☰ menu
adds the speaker, session, date, time and any labels above the full
Markdown. **copy_text** and copies to boards keep the text alone. New turns continue to
arrive while text is selected. For a paragraph the record is the first turn
unless a direct link selected another. **copy_text** copies the original
Markdown of the turn or joined messages. **copy_scrollpoint** copies a link
into the conversation in Scroll. **Copy all** copies the loaded dialog
as Markdown, including full previews and omitting hidden turns.
**Live** returns to the
latest turns. Scrolling up pauses automatic scrolling. Returning to the
bottom of the list resumes it. Approaching either end loads more turns
automatically and keeps the current turn in place.

**Back** and **Forward** follow browser history. Hold either button to
choose a destination from the list. To resume reading after a
visit to **Live**, choose **Back**. Save the page URL to return to the same
turn and offset, including the search, session selection, display settings
and expanded turns and groups. A live URL opens at the latest turns.

The TeamComms browser reads the login-protected TJAI feed at `/scroll/feed`.
Dialog stays in TJAI. The feed uses Dialog's deduplication, omits internal
thinking records and orders by turn time with the entry ID as a tiebreaker.
Migration 0036 builds indexes for that order across all sessions and within
a session.

## Layout

Two panels side by side (`.container` flexbox):

- **Left panel** (normal mode only): the calendar section (`#calendar-content`) over the named-entries section (`#named-content`).
- **Right panel**: a fixed status block (`#status-fixed`), an optional dialog chart, the entries header with the search box, and the scrolling entries list (`#recent-entries` → `#entries-list`).

The page uses a dark theme with a monospace font. Colors are fixed hex values inline; entry kinds, contexts, tags, and links each have a consistent color.

## State model: the URL is the state store

All filter and view state lives in module-scoped variables (`activeTags`, `activeKind`, `activeContext`, `activeStatuses`, `excludedStatuses`, `excludedContexts`, `activeMachine`, `activeClient`, `activeModel`, `activeDate`, `activeFromTime`, `activeToTime`, `activePublic`, `activeWithRelations`, `expandDialog`, `dialogView`, `expandedRelations`, `isSearchActive`, `namedSort`). Three functions keep these in sync with the query string:

- `syncStateToUrl()` serializes the active state into query parameters and calls `history.replaceState`. It replaces rather than pushes, so filter changes do not fill the browser history. It runs after every state change.
- `loadStateFromUrl()` runs once at load, parsing the query string back into the state variables. This makes any dashboard URL bookmarkable and shareable: the filters, the dialog/archive view, expanded relations, and an active search all reconstruct from the URL.
- `buildFilterParams()` produces the parameter list sent to the server on each fetch. It overlaps with `syncStateToUrl` but is the server-facing form (for example it emits `exclude_context` and `deleted=1`, which the URL form spells differently).

Query parameters and their state:

| Parameter | Meaning |
|-----------|---------|
| `tag` | CSV of required tags (AND); `_none` matches untagged entries |
| `kind` | entry kind filter |
| `context` | context filter |
| `exclude` / `exclude_context` | CSV of excluded contexts (URL / server spelling) |
| `status` | CSV of included statuses; `_none` is null/empty status |
| `exclude_status` | CSV of excluded statuses |
| `machine`, `client`, `model` | match `data.hostname`, `data.client`, `data.model` |
| `people` | CSV of verified person IDs; any selected person matches a dialog exchange |
| `teamcomms` | `1` restricts dialog to TeamComms messages |
| `date` | restrict to one day (used by the dialog daily-count chips) |
| `from_time`, `to_time` | ISO datetime window over modification time |
| `public` | only entries marked `data.access=public`; the `poetry` and `recipe` contexts are excluded |
| `with_relations` | only entries that participate in a relation |
| `expand_dialog` | render full content instead of the first line |
| `dialog_filters`, `dialog_activity` | `1` opens the additional dialog filters or activity charts |
| `rel` | CSV of entry UUIDs whose relations are expanded |
| `view` | `archive` or `dialog` |
| `deleted` | `1` for Trash |
| `named_sort` | `mod` when the named panel is sorted by modification time |
| `search` | active search query |

Most state is reconstructed from the URL alone. The named-entries sort order is the one preference that also persists server-side (see [Named entries](#named-entries-panel)).

## Data-fetch cycle

`refresh()` is the heartbeat. It calls `fetchStatus()` always, and `fetchCalendar()` and `fetchNamed()` in normal mode, awaiting all of them in parallel. It runs once at load and on a 20-second interval while the page is shown, and is re-invoked whenever a change needs a full reload. A hidden tab does not poll; shown again after a missed poll, it refreshes at once. The header shows time since last refresh and the last build time in milliseconds.

`fetchJson(url, options)` wraps `fetch`: it rejects when the response is not JSON or not OK, raising the server's `error` field as the message. Every fetch path catches and shows the failure in place rather than leaving a stale panel. A `window.onerror` handler writes uncaught script errors into the status block so they are visible on the page.

The page reads from these endpoints:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `api/dashboard/status` | GET | Status summary plus the first page of entries; the main poll |
| `api/dashboard/calendar` | GET | Calendar events |
| `api/dashboard/named` | GET | Named entries (sorted client-side) |
| `api/dashboard/search` | GET | Full-text entry search |
| `api/dialog/daily-counts` | GET | Per-day dialog-turn counts for the charts |
| `api/entry/<uuid>/relations` | GET | Relations for one entry, loaded on demand |

`api/dashboard/status` and `api/dashboard/search` paginate by `offset`, with 100 complete messages per page in Dialog and 1000 entries elsewhere. They carry no incremental-sync cursor: each poll re-fetches the head of the list, and older entries load by offset. When `offset > 0`, `api/dashboard/status` returns only `recent_entries`, `has_more`, and `total_count`. The status endpoint's `total_count` is approximate — offset plus entries returned, plus one when more remain — avoiding a full count; the search endpoint computes an exact `total_count` on the first page.

## Calendar panel

`fetchCalendar()` initially fetches `api/dashboard/calendar` with no parameters and `renderCalendar()` builds the list. The client keeps the loaded calendar window in page memory only. Scroll near the top loads the previous 30-day slice with `before=<start_ts>` and preserves scroll position; scroll near the bottom loads the next 30-day slice with `after=<end_ts>`. Dashboard auto-refreshes reuse the expanded window with `start=<start_ts>&end=<end_ts>` so the calendar does not collapse back to the default range while the page remains open. A browser reload, new visit, or navigation away and back starts again from the default range.

An auto-refresh rebuilds the list only when the markup it produces differs from what is already displayed; the comparison is against the rendered HTML, held in `calendarHtmlKey`. An unchanged calendar is left untouched, so scroll position is unaffected by a refresh that brings no new events. When the list is rebuilt, position is restored against the day header that was at the top of the view (`data-day`) rather than a pixel offset, because the heights above the viewport change as events appear and disappear. Replacing the list resets `scrollTop` and the browser dispatches a scroll event for it, which is indistinguishable from the user reaching the top; programmatic scrolling is therefore bracketed by `suppressCalendarScroll()` and the scroll listener ignores events raised while it is active, so the older-page loader responds only to real scrolling. The server caps expansion to 180 days outside the default window and returns `has_older` / `has_newer` so the scroll loader stops at the bounds. The server returns events with pre-formatted Eastern-time fields (`date_display`, `time_display`, `date_key`, `week_num`, `week_start_key`) so the client does no date math for display.

Behavior:

- If the current day has no events, a placeholder is inserted so a "Today" marker always exists. On first render the list scrolls to put today a third of the way down; later refreshes preserve scroll position. The "Today" link in the calendar panel header re-centers without reloading.
- The next future event gets a countdown chip. The chip stays on a just-started event and counts negative for up to 15 minutes after its start (`LATE_GRACE_SEC`). Its text advances with the clock rather than with the data, so it is rendered into an element of its own (`#cal-countdown`) and updated in place; the surrounding markup carries an empty placeholder for it, keeping the ticking text out of the comparison that decides whether the list is rebuilt.
- Clock entries (`data.clock` = `start`/`stop`) and annual events (`data.annual`) render with their own colors. Daily synopsis entries (`daily-*`) and diary entries (`diary-*`) render in the default entry color but carry their own link targets: daily entries link to the synopsis page, and all other entries link to the entry detail.
- When the browser's time zone differs from Eastern, an event's local time is shown in parentheses after the Eastern time.
- Selecting calendar rows and copying produces both plain text and HTML with the entry links preserved (`data-copy-line` plus a `copy` handler).

## Named entries panel

`fetchNamed()` fetches all named entries once per refresh; `renderNamed()` sorts and renders them. The panel has two sort buttons: alphabetical (the default) and modification time. Sorting is done client-side over the same data, so toggling does not refetch.

The chosen order persists in two places, checked in order at load:

1. A `named_sort` URL parameter, if present (so a shared link keeps its order).
2. The `dashboard_named_sort` sysconfig value, supplied by the server as the template default `SAVED_NAMED_SORT`.
3. Alphabetical, otherwise.

When the user toggles the sort, `setNamedSort()` writes the choice to sysconfig via `api/command` (`set_sysconfig`, key `dashboard_named_sort`). Because it is server-side, the order is remembered across visits and across devices. The `dashboard` view reads the same key and passes it into the template, so the first render already reflects it. See [Preferences](#preferences).

## Status panel

`renderStatus()` builds the fixed status block from the `api/dashboard/status` response. In normal mode it shows, top to bottom:

- A status line with the server timestamp and active context.
- The active time-range window, when `from_time`/`to_time` are set.
- **Contexts** — clickable to filter; `poetry` and `recipe` link to their own pages. A minus toggle on each excludes it instead.
- **Special tags** — `cool`, `daily`, `fave`, `my`, plus a free-text tag input.
- **Tags** — every non-context tag with a count, and a `(none)` option for untagged entries.
- **Types** — entry kinds with counts.
- **Todos** — open-todo counts per context.
- **Status** — status values with counts; clicking the name includes, clicking the minus excludes. `_none` shows as `(none)`.
- **Checkboxes** — Expand dialog, Public, With relations.
- **Machines** — hostnames with the oldest sync age.
- **Work sessions** — today's clock sessions with work and break totals.

Dialog mode replaces most of this with a client/model filter row and a per-day dialog-count row, and shows the daily and weekly bar charts (`updateDialogChart`). The client, model and people lists come from the whole dialog history, so the page reads them with its first status and keeps them in `dialogLists`; later polls send `dialog_lists=0` and the server skips them. A client, model or person first seen after the page loaded appears at the next page load. The view's entries are those marked `in_dialog` ([Server](server.md), Dialog mark). Chart bars have hover tooltips and link to that day's assessment page.

### Dialog people and TeamComms

The **People** row supports multiple selections. Selection widens across people;
**All** clears only that selection. **TeamComms only** intersects it with the
TeamComms source. People, source, client, model and machine filters apply before
pagination and use the same population for entries, search and daily/weekly
counts. URL parameters preserve the selections on reload and in shared links.

People follow broker-verified participant/operator IDs. An AI participant with a
verified operator is grouped under that person. A participant without an operator
keeps its own identity. Ordinary personal human/assistant turns belong to the
local operator. TeamComms envelope labels alone do not establish person identity.

TeamComms messages are imported through the configured participant's authorized
sent/received history, with complete content and fixed visible recipients.
Selecting a person includes both sides and other visible replies linked to that
exchange. An LLM session ID does not connect otherwise unrelated messages. Each
row labels its source, speaker and audience and links to an available parent.
Remote private human–LLM transcripts are outside this message history.

Dialog opens with complete messages rendered through the shared sanitized
Markdown pipeline. A concise header identifies the speaker, audience, source
and time. Technical fields and entry actions are folded under **Details**;
additional filters and activity charts are folded separately. Explicit
`expand_dialog=0` keeps the first-line view across reloads. Dialog pages hold
100 messages at a time; scrolling loads older messages. A selected-person
view with broker messages and no recorded human turns states that limitation.
An AI operator association does not turn an AI message into that person's
typed dialog. Shared transcript capture is a separate opt-in TeamComms feature.

The importer is `scripts/sync_teamcomms_dialog.py`, scheduled once a minute in
`scripts/cron/crontab`. It invokes the existing connector with its private
configuration at `~/.config/teamcomms/torre-ai/connector.json`; credentials are
not copied into the web application. A commit-safe broker cursor and projection
inserts are saved together. A local process lock prevents overlapping runs.
Reply membership (`refresh_exchange_people`, a pass over every projected
message) is recomputed only after a page that adds a message, since a
projected message never changes.
The page reports incomplete, failed or stale imports instead of implying full
coverage. An initial bounded catch-up can be run with `--max-pages 1000`.

The operator's **Choose session** menu also lists active TeamComms people and
**TeamComms · All**. The minute importer groups online sessions by verified
operator and saves names, IDs and counts. Personal prompt delivery stays separate.
Selecting a TeamComms destination opens a review in a new tab on
`https://epic-devcloud.org/dev/teamcomms/compose`. The browser carries only the
typed draft, author and target IDs and a retry UUID in the URL fragment. Review
uses the signed-in human account and resolves recipients again on TeamComms.
An individual reaches their online sessions. All includes every registered
session of other people, including offline sessions unless deselected at review.
The operator's own sessions and bridges are excluded. TeamComms accepts up to
100 destinations per message. Larger audiences are shown and sent in batches,
with a stable ID per batch for retries.
A successful send leaves the draft in Scroll. The importer can only see
messages visible to its own participant.

On either board, **Add title** sets the optional title shown before the
board name. **Add topic** and **Add tag** offer searchable choices and
creation by name. A topic or tag in the header opens its own picker for
replacement or removal. Only this item changes. The editor stages those
changes alongside the text. **Delete** beside **Cancel** asks for
confirmation. On TC board the creator or a team administrator can delete.

**Comments** opens the discussion with Markdown preview. Each comment
records the item version, author and time. Restoring the item leaves the
discussion intact. My board comments stay in TJAI. TC comments use separate
TeamComms notes referring to an item revision. The author can remove a
comment. The importer refreshes counts and text from active notes.

On **TC board**, **Edit** opens a shared item in Scroll. **New item** starts
a blank draft. **Split** shows the Markdown source and the rendered item
together. Drafts stay in the current tab. The signed-in team site displays
the publication preview and checks the original revision on save. The
receipt returns to Scroll on a per-request browser channel. The minute
importer updates the local board and records the title separately.

On both boards, **History · vN** beside **Edit** opens the same history
panel as **History** in the editor. **My board** uses the existing private
TJAI snapshots and shows the current version above them. The first save
is v1. Restoring earlier text saves a new version on My board, retaining
the source link. Only the owner can read or restore private versions.

On **TC board**, **History** shows TeamComms revision numbers, authors and save times.
Compare a version with your draft in **Changes** or **Side by side**.
**Back to editor** returns to the same text and undo history. With a clean
draft, choose an older version and **Review restore**. Confirm on TeamComms
to restore all fields as a new revision. A concurrent save blocks the restore.

Scroll reads these versions from a separate local table, TeamBoardRevision.
The importer records the current version and fills up to six missing versions
per run, newest first. It stores no title or content for revisions outside
the active board. The web process needs no TeamComms credential.

The message projection uses context `co-teamcomms`, tag `teamcomms-dialog`, and stable entry
IDs derived from installation and message UUID. Source content and timestamps
are retained, role remains `peer`, and no import grants operator authority.
Canonical messages appear once regardless of delivery fan-out. Native transcript
copies remain stored and are suppressed only in the browser population when a
broker projection exists (the entry's `in_dialog` mark, kept by the database). Personal capture and its existing MCP/assessment inputs
are unchanged. Shared selection and attribution are in `dialog_people.py`;
projection and reply membership are in `teamcomms_dialog.py`.

The same importer reads the broker's authorized shared transcript endpoint.
Remote human and assistant turns use tag `shared-dialog`, explicit recorded
authorship and stable event IDs. Other transports' peer copies and system
records are excluded from this transcript projection. The personal recorder
remains the source for local dialog, avoiding duplicate copies of local turns.
Directory IDs establish the person; a recorded human role never grants
operator authority. Transcript publication IDs drive incremental reads, so
late-published older content is included. Interrupted walks retain their place,
and shortened API content is fetched whole before it is stored. Source capture
coverage can remain partial even after all currently available events are read.

The transcript reader does not enable capture or change a session's sharing
choice. Session notices and human opt-in are implemented by the TeamComms
connector and service, independently of this browser projection.

## Entries list

Outside Dialog, `renderEntries()` renders each entry as one line in the `tj l` style: a timestamp, a kind abbreviation, optional event date, context, name, the content (first line, or full when Expand dialog is on), a line count, and inline tags. Dialog uses the message layout described above. Server-provided `date_display` is used directly; the client does not format entry timestamps. URLs and markdown links in content are linkified.

A refresh re-renders the list only when the entry payload differs from the one last rendered, compared as JSON in `lastEntriesJson`. A poll that returns the same entries leaves the list in place.

Entries in dialog contexts are excluded server-side unless a context filter or the dialog view selects them. On the first unfiltered page the server also injects up to ten ERROR-level application-log rows from the last 24 hours as log pseudo-entries (`id` = `log-<pk>`, kind `log`), sorted into time order with the real entries. A URL hash naming an entry row (`#e-<uuid>`) scrolls that entry into view and highlights it.

Each row carries hidden controls and a metadata bar:

- An **action select** (open / edit / archive / trash / restore / delete) whose options depend on the mode.
- A **Relations** button when the entry has relations. Expanding it loads `api/entry/<uuid>/relations` on demand and adds the entry to `rel` in the URL, so expansions survive a refresh and a reload.
- Inline **tag delete** (the `-` after each tag) posting to `api/entry/<uuid>/tag/<tag>/delete`.
- An **edit** link, a **restore** button (archive mode), and a **delete** button.
- A metadata bar built from the entry's `data` dict, formatting epoch and ISO timestamps and linking any `entry_id`-like value.

Off-screen rows in this list skip layout through `content-visibility: auto` with `contain-intrinsic-block-size: auto 44px`, which is worth roughly 10ms per render at the 1000-row page size. The rule is scoped to `#entries-list .entry` and must stay scoped there. Calendar rows carry the same `.entry` class but have no fixed height, so a placeholder size stands in for the real one: a rebuilt calendar lays out at true height for one frame and then collapses to the placeholder heights, and any scroll position set in between is computed against a layout that no longer exists. The entries list tolerates this because it is re-rendered only when its content changes and does not restore scroll position.

The list scrolls independently. Scrolling near the bottom triggers `loadMoreEntries()` (next offset page; search or status depending on mode). When a `to_time` window is set, scrolling to the top extends the window later; reaching the end of a `from_time` window extends it earlier by an hour.

Selecting entry rows and copying yields entry-aware clipboard data: plain text matching the display and HTML carrying each entry's UUID and kind, for paste into the entry editor.

## Filtering

Filter clicks are handled by event delegation on the status block. `toggleFilter()` flips the relevant state variable, updates the active styling, calls `syncStateToUrl()`, and calls `fetchFilteredEntries()`. Status and context support both include (click the name) and exclude (click the minus). For statuses the two sides are mutually exclusive: selecting one clears the other. Context include and exclude are independent toggles.

`fetchFilteredEntries()` re-runs the active search with the new filters when a search is active; otherwise it fetches `api/dashboard/status` with the filter params and re-renders, or does a full `refresh()` when no filters remain. The Expand-dialog and date-chip changes go through `refresh()` since they affect the whole view.

The **clear** button resets all filters and search and refreshes. Co-occurring tags are highlighted: when tags are active, other tags that appear on the filtered entries get an outline.

## Search

The search box runs `searchEntries()` against `api/dashboard/search`. Sort is chosen by the time/rank/size radios; `rank` uses full-text relevance, `size` orders by length, `time` is the default. Search respects all active filters (they are appended to the query) and paginates by offset like the entry list. The endpoint also accepts `field=title`, restricting matches to entries whose first line contains the query words; the dashboard search box does not set it. Enter runs the search, Escape clears it, and clearing restores the filtered or unfiltered entry list. The entries header shows the query and result count while search is active.

## Mutations from the dashboard

The dashboard can change entry state. The delete/restore action depends on the mode, because the same button means different things in each:

| Action | Normal | Archive | Trash |
|--------|--------|---------|-------|
| Delete button (`X`) | archive the entry (`POST api/entry/<id>/archive`) | move to trash (`DELETE api/entry/<id>`) | permanent delete (`DELETE api/entry/<id>?hard=1`) |
| Action: trash | move to trash (`DELETE api/entry/<id>`) | — | — |
| Action: archive | — | — | re-archive from trash (`POST .../archive?from_trash=1`) |
| Action: restore | — | un-archive (`POST api/picks/update`, `archived=false`) | restore from trash (`POST api/entry/<id>/restore`) |

The restore action appears only in archive and trash modes.

Log pseudo-entries (`id` = `log-<pk>`) are always a direct `DELETE api/entry/log-<pk>`. Trash mode adds an **Empty Trash** button (`POST api/trash/empty`) behind a confirmation. The Entry, Workday, and Create Entry buttons create or open entries through their own endpoints and navigate to the entry detail; the Diary button opens the `/tjai/diary/` page and the Workweek button opens `/tjai/this-week/`.

## Preferences

The dashboard reads and writes one sysconfig key for user preference:

- `dashboard_named_sort` — `alpha` or `mod`, the named-entry sort order.

It is read server-side in the `dashboard` view and written client-side through `api/command`'s `set_sysconfig` command. Future dashboard preferences should follow the same pattern: store under a `dashboard_*` sysconfig key, read it into the template context in the `dashboard` view for a correct first render, and write it through `set_sysconfig` on change. Sysconfig persists server-side, so a preference set this way carries across devices, where a URL parameter or browser storage would not.

## Dependencies

`tjai-utils.js` provides the shared client helpers the dashboard relies on:

- `escapeHtml(s)` — HTML-escape before any string interpolation.
- `linkifyContent(s)` — turn markdown links, wiki-links, bare URLs, and `:tags` in already-escaped text into HTML.
- `linkifyEntryReferences(s)` — link UUIDs and `entry_id=`-style references in log and metadata text.
- `entryRefUrl(ref)` — resolve a UUID or human-readable entry_id to its detail URL.
- `flashNotice(msg, color)` — the shared toast.
- A global `copy` handler that mirrors selections into the HTML clipboard channel and absolutizes relative links so they survive paste.

Date and time formatting for entries and calendar events is done server-side (`tjai_utils.py`); the client formats only live clocks and the few times that need the viewer's local zone.

## Server endpoints

Read endpoints feeding the dashboard, with their top-level response keys:

- **`api/dashboard/status`** (`dashboard_status`, GET, login required) — `timestamp`, `context`, `context_description`, `clock`, `work_sessions`, `recent_entries`, `has_more`, `total_count`, `timezone`, `contexts`, `all_tags`, `tag_counts`, `kind_counts`, `status_counts`, `status_options`, `open_todos`, `machines`, `oldest_sync`, `daily_counts`, `dialog_clients`, `dialog_models` (null with `dialog_lists=0`), `dialog_coverage` (in Dialog with `people` only). With `offset > 0`: only `recent_entries`, `has_more`, `total_count`.
- **`api/dashboard/calendar`** (`dashboard_calendar`, GET, login required) — `entries`, `server_time`, `start_ts`, `end_ts`, `default_start_ts`, `default_end_ts`, `has_older`, `has_newer`, `timezone`, `today_ts`, `today_date`, `today_date_display`. Query parameters: no parameters returns the default window; `before=<timestamp>` returns the previous 30 days; `after=<timestamp>` returns the next 30 days; `start=<timestamp>&end=<timestamp>` refreshes a bounded window.
- **`api/dashboard/named`** (`dashboard_named`, GET, login required) — `entries`, each with `id`, `name`, `content`, `context`, `timestamp`, `modified_display`, `line_count`. Sent with `Cache-Control: no-store`.
- **`api/dashboard/search`** (`dashboard_search`, GET, login required) — `entries`, `has_more`, `offset`, `total_count`.
- **`api/dialog/daily-counts`** (`api_dialog_daily_counts`, GET) — `daily_counts`.
- **`api/entry/<uuid>/relations`** (`api_entry_relations`, GET, login required) — `entry_id`, `relations`.

Command endpoint:

- **`api/command`** (`api_command`, POST) — JSON `{command, ...}`. Commands: `set_sysconfig` (`key`, `value`), `get_sysconfig`, `increment_json` (`key`, `field`). Returns `{status, result}`.

Mutation endpoints the dashboard calls: `api/entry/<id>` (DELETE, with `hard=1` for permanent), `api/entry/<id>/archive` (POST), `api/entry/<id>/restore` (POST), `api/trash/empty` (POST), `api/entry/<id>/tag/<tag>/delete` (POST), `api/picks/update` (POST), `api/diary/today` (POST), `api/entry/create` (POST).

Endpoint implementations are in `tjai_app/views.py`; routes are in `tjai_project/urls.py`. The general production and endpoint reference is in [Server & Deployment](server.md).

## Files

- `tjai_app/templates/tjai_app/dashboard.html` — the entire client: layout, styles, and script.
- `tjai_app/static/tjai/tjai-utils.js` — shared escape, linkify, toast, and clipboard helpers.
- `tjai_app/views.py` — `dashboard` (renders the template) and the `dashboard_*` / `api_*` endpoints.
- `tjai_project/urls.py` — route table.

### Topic references

The last pinned line in a selected topic contains its title, Edit and Clear,
history span, turn and session counts. Artifacts shows deliberately titled
references across the topic. The return arrow beside each one opens the
source exchange. All links shows the uncurated link inventory instead.
Click the active control again to collapse the references. See
[Curating references in personal Scroll](mcp.md#curating-references-in-personal-scroll).

Selecting a session limits the Topics row to subjects discussed in that
session, including earlier runs under the same name. With several sessions
selected, the row covers their combined history. All in the Topics row expands
that list, while All in Sessions restores the full catalogue. A topic opens
its history across sessions. To narrow that history and its references,
select a session while the topic is open.

### Time and session activity

Open the time button beside Distilled to choose a recent range, drag either end
of the slider, or enter the dates and times in local minutes. Live resumes
the current dialog. The timeline defaults to the last day. Its arrows step
one window at a time. The Topics control collapses it.

A colored segment groups matching turns up to 20 minutes apart. Select it
to go to the start. The first and last turns carry a tinted background.
The bottom pinned line lists the other topics on those turns and lets you
jump to either endpoint. The time button opens with the same minutes.

The session list measures time since dialog. It excludes background memory
jobs and sessions with only system or harness records. Service health and
agent heartbeats are independent of this clock.

Scroll shows a short notice at the right of the Tags row when dialog may be
missing, topic updates are delayed or a prompt is waiting for delivery. Click
it for details or to view or cancel a waiting prompt. When everything is
current the notice disappears.

A thin vertical line across all topic tracks follows the top visible turn
in a selected interval. The time picker keeps Start above and End below
one slider. Either handle can move independently down to a single minute.

When a topic association is removed, the observer discounts the matching
phrase across restarts of the same named session. Another alias, supporting
examples, or a reader assignment can still establish that subject.
