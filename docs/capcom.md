# Capcom

Capcom is a live notice page: a single reverse-chronological feed of notices
from the systems and activities the user follows, with persistent read/unread
state, beside a panel showing current system state and pinned bookmarks. It
is served at `/tjai/capcom/`. The name is the Mission Control capsule
communicator (CAPCOM), the one console permitted to speak to the crew: only
deliberate, curated emissions from followed systems reach the feed.

The page, notice store, ingest endpoint, dispatcher, and in-process TJAI
emission hooks are implemented. External collectors and listen hooks land
one at a time.

## Purpose

Existing tjai views are retrospective (the daily synopsis assesses the
previous day), source-organized (the RSS and Picks pages), or forensic (the
Agent Log). None shows what has happened across followed systems since the
last look. Capcom fills that gap with the mail-inbox model: one linear feed
of heterogeneous items, an unread count that says whether anything needs
attention, and per-item read state so nothing scrolls away unseen. The
distinction from the RSS page is structural — the RSS page organizes items
by source; Capcom is one stream with filtered views over it.

## Layout

Two panels:

**Poke** beside the pads and Inflight opens the shared attention page
([Poke](poke.md)): short explained requests and retained proposals, an
attention count, and a stable link for every item. Its current item is carried
as `?view=poke&id=<entry_id>`; `/tjai/poke/<entry_id>/` opens that exact view.

- **Left panel — pads, state, and pins.** A fixed pad line at the top —
  **Notepad · Pouch** — opens a content-only editor in the right panel over
  one canonical TJAI memory entry per pad: `capcom-notepad`, the user's
  scratch surface, and `capcom-pouch`, the exchange surface between the user
  and LLMs, where write-ups and handoffs are placed for immediate pickup and
  wiped by the consumer; entry versioning retains what wipes remove. The
  editor page carries the two pads as tabs. An explicit `?pad=` selection is
  remembered in the `capcom_pad_last` sysconfig key and a bare load serves
  the last-visited pad. Selecting the pad already shown, from the pad line
  or the editor's tab, reloads it from the server. The editor has no Save
  button or metadata controls. Content writes immediately to a per-tab local
  recovery draft, autosaves after a short pause, and forces a server flush
  when the editor, Capcom tab, or Chrome window loses focus and when the page
  is hidden or closed. Saves use the ordinary versioned entry endpoint and
  its inclusive stale-content merge. Database row locking serializes nearly
  simultaneous tab saves. The first save of each focus/edit session creates
  a pre-edit version; a compact **history** link opens the conventional entry
  editor and version history in a new tab. Only save failures are surfaced.
  Beside **Pouch** in the editor's tab bar, **prettified** switches between
  the source editor and a rendered Markdown reading view. The preference is
  remembered in the browser across reloads and pad visits. Headings, lists,
  tables, links, code, and math use the existing sanitized Markdown renderer.
  The reading view renders the current editor buffer; switching modes does
  not rewrite the entry or discard pending edits. Turning prettified off
  restores the same editor. External links open in a new tab.
  Current-state tiles follow: compact
  indicators for sources with a meaningful present state (service health,
  testbed and production activity, the Ahbazon gate camp). Tile values are
  read from a `capcom_state` sysconfig key that sources update alongside
  their event posts, so state never derives from feed rows. When a future
  timed calendar entry exists, a synthetic **meeting** tile is always
  last and shows its start time, weekday when beyond today, title, and compact
  live countdown. It links to the
  entry editor in a new tab. Below the tiles,
  a pinned shelf listing entries carrying the `:pin` tag.
  Pinning by tag means any entry can be promoted to or removed from the
  shelf from wherever it is displayed, there is no separate curated document
  to maintain. A named entry is labeled `@name`; an unnamed entry uses its
  first content line, with Markdown links flattened to their visible labels.
  A bookmark entry whose entire first line is an HTTP(S) Markdown link opens
  that destination in a new tab; its dot menu adds **edit** to open the TJAI
  bookmark entry. Other pins open their TJAI entry directly in edit mode.
  The shelf has a hand-ordered top group over a reverse-time remainder:
  pins whose UUIDs appear in a `capcom_pin_order` sysconfig key render
  first, in key order, and the remaining pins follow in reverse time order.
  A synthetic `<weekday> <month> <day> · Diary · Synopsis · Ideation` line is
  always first. Its date is plain text; the three labels open that Eastern
  date's diary editor, daily synopsis, and ideation entry in new tabs. It is
  independent of entry membership and pin ordering.
  Below the pins, an **Inflight** shelf is the quick list of activities with
  work outstanding: the todos with status `inflight`
  ([Inflight Todos](inflight.md)) that have at least one open item, most
  recently touched first, each with its open-item count and age; a click
  opens that activity in the right panel's Inflight view, whose index carries
  every inflight todo whether or not anything is open.
  State tiles are click-drag ordered through the `capcom_state_order`
  sysconfig key. Every state tile gets the same compact three-dot menu with
  one action, **update**. For an enabled poll source it forces only that state;
  grouped sources still share their transport fetch, but only the selected
  returned state is applied. For listen, missing, disabled, or unregistered
  state sources it is a no-op and says why. Linked tiles continue to open
  their source page in a new tab.
  Each real pin has a compact vertical-dot menu. Regular pins offer **pin to
  top** and **unpin**; top-group pins offer **unpin from top** and **unpin**.
  The **unpin** action removes the `:pin` tag and the entry from the shelf. Drag reordering
  within the group rewrites the key through `set_sysconfig` per the dashboard
  preference pattern (see [Dashboard](dashboard.md)). Top-group membership
  and order both live in the sysconfig key — the entry carries
  nothing beyond `:pin` — so ordering touches no entry state and needs no
  new Capcom-specific entry state. The Chrome extension can add `:pin` and
  top-group membership while saving an entry. Key UUIDs whose entries are
  no longer pinned are ignored at render and dropped on the next write. Duplicate UUIDs are
  collapsed on render, insertion, and drag save; feed refreshes do not
  rerender the group while a drag is active.
- **Right panel — selectable views.** A row at the panel's top left selects
  the view, carried in the URL. **Feed** (default): reverse-chronological
  notices with read/unread rendering, filter controls, an unread count, and
  an Update button at the panel's top right that runs all poll sources
  immediately. **Inflight**: the inflight todos index or one activity's
  live view ([Inflight Todos](inflight.md)), an iframe like the pads, with
  the activity carried as `id` in the URL. **Config**: the source registry,
  displayed and edited in place. Registry changes save automatically.

The feed carries events; the tiles carry state. Collectors emit a notice on
a state transition (camp up, run finished), not while a condition persists,
and the current condition is always readable from the tiles. This division
keeps the feed quiet enough to trust.

## Notice model

Notices are high-volume operational rows and live outside the entry system,
following the precedent of `RssItem` and `AppLog`. A `Notice` row carries:

- `timestamp` — last update
- `first_seen`
- `source` — registry key of the emitting system or collector
- `severity` — `info`, `ping`, `warning`, `alarm`. A ping is a dated
  obligation rather than a condition, something a person owes, raised
  ahead of its due date and cleared when someone says it is done
  (swf-monitor `docs/PINGS.md`); it ranks above informational because it
  wants an answer and below warning because nothing is wrong yet, and the
  owning system re-emits it at alarm once it is overdue. The feed filters
  on severity through the URL, so `?severity=ping` is the standing list of
  what is owed.
- `title` — the one-line notice text
- `url` — deep link into the page or system the notice concerns; optional,
  and never self-referential — link-free notices are a normal category
- `was_read`
- `archived` — threading boundary and notices excluded by feed policy
- `dedup_key` — groups repeated notices on one ongoing condition
- `count` — occurrences threaded into the row

Threading is applied at ingest: a notice whose `dedup_key` matches an
unarchived row updates that row — the timestamp and count advance and
`was_read` clears — rather than inserting a new one. A read notice remains
in the feed greyed out; `archived` is an internal threading boundary with
no interface surface. Notices are retained indefinitely by default. The
`capcom_retention_days` setting permits an explicitly configured finite
retention period; `-1` means indefinite retention.

The feed is deterministic — no ranking or model-based selection. Curation
happens at the source level: a source is either admitted to the registry or
it is not.

### MCP read access

`get_capcom(source=None, severity=None, since=None, unread_only=False,
limit=100, cursor=None)` exposes the same notice store to TJAI MCP clients. It
is read-only and never changes `was_read`. `source` matches a full source key
or a hyphen-delimited family: `source="swf"` returns every `swf-*` notice, and
an unknown source returns an empty result. Source keys are intentionally not
enumerated in the tool contract because producers evolve. `severity` accepts
`info`, `warning`, or `alarm`; `since` uses Eastern Time.

The response names its global unread count `total_unread_global`, independent
of filters. Raw notice `data` is omitted for context economy; its curated
`detail` value is included. Results are bounded and cursor-paged. Pagination
is best-effort on this live feed: threading can advance a notice timestamp
between calls and move that row across a page boundary.

SWF-side notices are drained by the dispatcher at roughly ten-minute cadence.
Absence of a notice within the last poll interval is not evidence that the
event did not occur.

## Collection

The kind of information determines how it is collected, inside a credential
boundary: no personal-system credential is ever held by an external system.
Discrete events from systems inside that boundary — the tjai pipeline,
corun-ai, primus, pax-eden — are pushed to the ingest endpoint at the moment
they occur; cron completion, report creation, transition, and failure notices
must not be rediscovered by polling. An external system such as SWF cannot
push, since pushing would place a tjai credential in that system. It buffers
its discrete events in a notices endpoint on its own side, and the dispatcher
drains that buffer with a persistent cursor on its poll tick; event latency
is bounded by the poll cadence. Continuously sampled state may be polled when
that is the natural interface. A state collector is not a template for feed
delivery, and feed notices must not be added to a state endpoint for Capcom
to discover later; a drained notices buffer is a dedicated event feed,
distinct from state.

All notices pass through one implementation: an `emit_notice()` helper
holds the threading and dedup logic. The bearer-authenticated
`POST /tjai/api/capcom/notice` endpoint wraps it for posting systems;
in-process emitters such as the overnight pipeline call it directly. A remote
producer POSTs `source`, `title`, `severity`, `url`, and `dedup_key` after its
event has been committed, and must not repeat a successfully accepted
one-time event. Second Life LSL scripts reach the endpoint via
`llHTTPRequest` with no intermediary.

Poll sources run from a dispatcher on a ten-minute periodic action. Each
source declares its cadence in the registry as a multiple of the tick; the
dispatcher runs the sources that are due and records scheduled last-run
times back in the registry. A state tile's Update command queues a separate
request that the action agent services immediately. Manual refreshes update
the tile without changing either the source or dispatcher periodic clock;
listen sources have no on-demand action.

### Source registry

The registry lives in a `capcom_sources` sysconfig key, displayed and
edited in the Config view as two sections: **feed** sources, which emit
notices, and **state** sources, which maintain a left-panel tile. A
registry row carries its kind, its collection mode, plus — for poll
sources — cadence, an enabled flag, and last-run time. The feed section
also shows each source's notice count over the trailing 24 hours. Row
deletion asks for confirmation and saves immediately:

- **listen** — the source posts to the ingest endpoint
- **poll** — a collector polls a read endpoint
- **missing** — the system exposes no usable status endpoint or hook

A system may register any number of sources: separate subscriptions — for
example several SWF feeds, or visitor sensors at different Second Life
places — are separate registry rows, each with its own source name. The
source name is the join key: notices, state tiles, and (for poll sources)
the dispatcher's collector table all reference it. Multiple state rows
returned by one endpoint may share a `collector` key; the dispatcher then
fetches that endpoint once and advances every grouped row's last-run time.

Every key stored in `capcom_state` must have exactly one `kind=state` registry
row. Poll rows must resolve through an implemented collector; listen and
missing rows deliberately make **update** a no-op. Deployment runs
`validate_capcom_sources` after migrations and stops before service reload if
a tile is missing its row, a state row is duplicated, its mode is invalid, or
its poll collector is not implemented. Adding a state therefore includes its
producer payload, registry row, and source documentation as one change; the
shared tile template supplies ordering and menu behavior automatically.

The `missing` state is deliberate: it records where a followed system needs
a status endpoint or callback that does not yet exist, so the gap is tracked
as a request to make of that system rather than worked around.

### Contract with sources

Capcom consumes what systems deliberately expose or emit. It does no
failure detection of its own: monitoring, watchdogs, and failure tracking
belong to the systems themselves, which may emit a curated alarm that
Capcom carries as a notice like any other.

## Initial sources

- **ePIC/SWF** (poll, state) — the generic swf-monitor endpoint returns
  complete Capcom payloads for `swf-system` (infrastructure/operations health
  only), `swf-panda` (global running jobs and 12-hour success percentage),
  `swf-alarms` (active alarm count), and `swf-bot` (Mattermost bot activity).
  A second generic endpoint receives the username configured by
  `CAPCOM_SWF_USERNAME` (default `wenauseic`) and returns `swf-user`, a one-line
  summary of that user's testbed and PanDA activity/state. All five registry
  rows share the `swf-monitor` collector; each returned entry is stored
  verbatim with `set_state(**entry)`.
  Section failures are source-owned `UNAVAILABLE` tiles; transport or contract
  failures raise a collector warning. SWF feed events are not returned by the
  state endpoints: the same collector's periodic pass drains them from the
  SWF notices buffer (`/api/capcom/notices/`), keeping its cursor — the last
  consumed `created_at` — in the `capcom_swf_notices_cursor` sysconfig key.
- **ePIC campaign delivery** (poll, feed) — the nightly SWF delivery rebuild
  buffers one notice when the recorded delivery day advances, or a warning when
  that rebuild fails. The producer supplies the title, direct URL, severity,
  and stable day-specific dedup key at job completion; the swf-monitor
  collector's drain delivers it on the next poll.
- **ePIC production report** (poll, state) — the `epicprod-report` tile shows
  the verdict from the latest daily campaign report and the time since that
  report. corun-ai owns the canonical assessment Page and returns its verdict,
  report timestamp, and direct report URL as a neutral Capcom payload;
  the dispatcher stores it without interpretation.
- **corun-ai run** (poll, state) — the `corun-ai` tile shows a short description
  of the latest run not submitted through the REST API, with time since that
  run and a direct result link when one exists. New Jobs carry explicit
  submission provenance; corun-ai's API audit log identifies historical REST
  runs. This tile and `epicprod-report` share one source-owned collection.
- **TJAI pipeline** (listen, in-process) — completion notices for research
  syntheses, Picks, the daily synopsis, ideation, AI performance
  assessments, and the weekly workweek summary. Each notice deep-links to
  its output. A producer emits one warning only after a terminal failure;
  retries and individual research-model completions do not emit notices.
- **TJAI system** (listen, in-process) — a notice when aggregate system
  health changes between green, yellow, and red. Routine health collection
  does not emit. The notice title names the causes at the new state's own
  level, so the reason for a transition reads directly from the feed line;
  the complete issue list, all levels, is the notice body. The notice links
  to the System page.
- **etaverse** (listen) — a warning when the asset store refuses a system
  writer's revision (a writer undoing the asset's last revision again, or
  over 60 system revisions of one asset in an hour). The hub posts over
  direct loopback; one notice per asset, a repeat threads onto it, and the
  notice links the asset's record.
- **corun-ai** (listen) — a notice when an interactive run is submitted,
  emitted from the submit path of the registration mechanism; runs
  submitted through the programmatic REST interface do not pass that point
  and generate no notice.
- **EVE Online** (poll, state) — the `eve-ahbazon` tile shows `CLEAR`,
  `ACTIVITY`, or `GATECAMPED`, mapped from Pax Eden's green, amber, and red
  logic for the Ahbazon side of the Hykkota and Lor gates only; the extra
  Shera gate and the reverse sides in Hykkota and Lor do not affect the tile.
  Pax Eden owns the gate selection, severity mapping, display value, color,
  and destination URL, returning a complete Capcom state payload. The Capcom
  dispatcher invokes that production Pax Eden producer every ten minutes and
  stores the returned payload. A data failure never leaves a stale status on
  the tile: Pax Eden returns `DOWNTIME` (yellow) when the failure falls in
  the EVE daily-downtime window (10:55–11:30 UTC) and `NO DATA` (red)
  otherwise, with failure markers the dispatcher strips before storage.
  Downtime-window failures are expected and emit no notice; other failures
  emit the collector warning only at three consecutive occurrences, counted
  in the `capcom_eve_ahbazon_failures` sysconfig row and reset by a
  successful poll. The tile links directly to that route's Pax Eden
  gatecheck page.
- **Server backup** (poll, state) — the `server-backup` tile reads as
  size-and-age of the last backup: when healthy the value carries the total
  dump size and the signed day-over-day size change vs the previous backup at
  0.1% resolution (`OK 156M +0.4%`), and the payload's `updated` field is the
  backup's own completion time. Problem states replace the value: `FAILED` (latest worker
  run failed), `STALE` (past the 26-hour window), `INCOMPLETE` (fewer dumps
  than the trailing week, or a zero-length dump), or a signed percentage when
  the total — or any per-database dump averaging ≥5MB — deviates more than
  20% from its trailing-week mean. The producer `scripts/backup_state.py`
  owns the thresholds; the dispatcher stores its payload verbatim. State
  transitions emit a feed notice (alarm for a failed run, warning otherwise,
  info on recovery); an outright worker failure additionally surfaces through
  the wrangler's uniform failure notices ([wrangler.md](wrangler.md)).
- **GitHub follow-ups** (listen, in-process; wrangler action
  `github-pr-followups`, hourly) — human activity on the issues and pull
  requests the user is part of, anywhere on GitHub. `scripts/capcom_github_prs.py`
  discovers them with two searches and no repository list —
  `involves:<login>` (authored, assigned, mentioned, or commented on) and
  `is:pr review-requested:<login>`, both bounded by `updated:>=<cursor>` —
  and emits a notice for each issue comment, review comment, submitted
  review, close, merge, or reopen since the cursor by anyone other than the
  user or a bot, and for each review request or assignment addressed to the
  user. Every event is its own notice row, dismissed by marking it read;
  the `dedup_key` names the event (`github-pr:<owner/repo>#<n>:<verb>:<time>`)
  and an event already in the feed is never emitted again, so a re-run or a
  `--lookback N` re-seed adds only what is new. A close without merge, a
  changes-requested review, a review request, and an assignment are
  warnings; the rest are informational. The notice links to the event itself
  and carries the item's title and the comment body as its detail. The
  cursor is the `capcom_github_prs_cursor` sysconfig row (newest event time
  processed); the first run looks back 14 days. The GitHub token is
  `GITHUB_PERSONAL_ACCESS_TOKEN` in the user's `~/.env`, read by the script
  directly; it is not placed in the deployed project `.env`.
- **Second Life** (listen) — visitor presence at monitored places via
  primus. Live data gathering there does not exist today (the capability
  is in legacy LSL scripts); this is the motivating case for direct posts
  to the ingest endpoint.
- **Curated alarms** — alarm-severity notices from systems that do their own
  monitoring, as they add that capability.

## Planned state additions

- **SWF DISpatcher** — one tile showing two rolling 24-hour counts: channel
  posts, and all queries to the bot including direct messages. SWF must own the
  counting semantics and return the display-ready state payload.

## Excluded by design

Candidate sources and features considered and not adopted:

- **PanDA pause and resume notices** — single and bulk task-operation
  requests and outcomes are retained as archived notices, excluded from the
  feed and unread count. The ingest writer applies this to the current
  `swf-notices` format and legacy `swf-panda-operations` format. Assessments
  that discuss a paused task remain ordinary notices.
- **Raw failure and watchdog streams** — noise; only curated alarms are
  carried, per the contract above.
- **Git and development activity** — already sufficiently visible through
  existing views and workflow. Review conversation addressed to the user on
  their own pull requests is a different thing — it needs attention and is
  easily missed in email — and is carried (see *GitHub PR follow-ups*).
- **Calendar and todos** — the full calendar and todo lists remain in their
  established views. Capcom shows only the next timed calendar entry as
  compact current state.
- **Weather alerts and KozyKorner presence** — neither needs a place here;
  KozyKorner already has higher visibility on its own.
- **Push alerting** — no outbound push channel (Telegram or otherwise) is in
  the design. Whether alarm-severity notices should reach another channel is
  deferred until the feed demonstrates the need.
- **Importance ranking** — the one mail-inbox feature not copied; the feed
  stays deterministic and complete.

## Feed mechanics

- Unread count in the page title, visible on the browser tab.
- A row click marks the notice read and, when the notice carries more than
  its row shows — a detail body in `data.detail`, or threading history on a
  coalesced item — expands that inline; clicking the row again or the
  expansion itself collapses it. The title of a linked notice opens its
  deep link in a new tab; a link-free notice is a normal category and
  renders as plain text.
- Each row carries a mark-read / mark-as-unread toggle immediately after
  the title, at row font size in a visible color; mark-all-read and
  unread-only controls sit in the header. Marking a notice unread advances
  its notice timestamp, moving it to the top of the reverse-time feed while
  preserving its original `first_seen` time.
- Read notices grey out, the whole line.
- **Load more** adds another 100 notices. Read actions and automatic refreshes
  refresh every loaded page, retaining older notices and their expanded
  details. Changing a feed filter starts again at the first page.
- `j`/`k` keyboard navigation through the feed.
- Filters (source, severity, read state) encoded in the URL, following the
  dashboard's URL-as-state convention, so every view is bookmarkable.
- A click on a notice's source label narrows the feed to that source; a
  second click on it shows every notice again. While the feed is narrowed to
  a source or a severity, an amber chip in the feed header names the filter
  (`Only etaverse · show all`), and a click on the chip clears both. A
  narrowed feed with nothing left reads `No notices match the filter.` The
  feed is never narrowed without that chip showing.

## Files

- `tjai_app/models.py` — `Notice` model (`capcom_notices` table)
- `tjai_app/capcom.py` — `emit_notice()`, state tiles, source registry,
  retention purge
- `tjai_app/views.py` — `capcom_page`, `api_capcom_feed`, `api_capcom_mark`,
  `api_capcom_pin`, `api_capcom_notice` (ingest), `api_capcom_run`
- `tjai_app/templates/tjai_app/capcom.html` — the page (feed and config
  views, tiles, pinned shelf)
- `tjai_app/static/tjai/sortable.min.js` — vendored SortableJS for pin drag
- `scripts/capcom_dispatcher.py` — poll dispatcher, run by the
  `capcom-dispatcher` action (periodic, 10 minutes)
- `scripts/capcom_github_prs.py` — GitHub follow-up collector, run by the
  `github-pr-followups` action (wrangler, periodic, hourly); `--dry-run`
  prints what it would emit, `--lookback N` re-seeds from N days back
- `tjai_app/management/commands/validate_capcom_sources.py` — deploy-time
  enforcement of the state-tile/source/collector contract
- `tjai_app/management/commands/capcom_delete_notices.py` — lists the notices
  of one source (`--source`, optional `--title-prefix`) and deletes them with
  `--apply`. Notices have no version history, so the delete is on the
  operator's word and is not recoverable
- Routine successful dispatcher cycles are deliberately absent from AppLog;
  collector failures, missing implementations, and meaningful cleanup remain
  logged.
- `scripts/agent_complete.py`, `scripts/assessment_claude.py`,
  `scripts/assessment_gemini.py`, `scripts/workweek_agent.py`, and
  `scripts/system_health.py` — in-process TJAI completion, terminal-failure,
  and system-transition emitters
- `tjai_app/action_runner.py` — terminal mechanical and dispatch failures
  from named Capcom producers
- `scripts/capcom_test.py` — functionality test (emit, threading, purge)
