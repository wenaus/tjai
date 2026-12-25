# Server & Deployment

## Production Environment

- **Server:** etaverse.com (AWS Debian), gunicorn behind Apache reverse proxy
- **Shell:** Bash only
- **Git repo (dev):** `/home/admin/github/tjai`
- **Production deployment:** `/var/www/tjai` (not a git repo)
- **Database:** PostgreSQL 15. `DJANGO_DATABASE_URL` is in `/var/www/tjai/.env` only. Server config: `shared_buffers = 1GB` and `shared_preload_libraries = 'pg_stat_statements'` (set 2026-07-19 in `/etc/postgresql/15/main/postgresql.conf`; the 128MB Debian default made every seq scan of `entries` bypass the buffer cache). PostgreSQL scans a table larger than a quarter of `shared_buffers` outside the buffer cache, and each such scan counts as disk reads in the health page's cache hit. The `entries` heap (271 MB in 2026-12) is past that quarter (256 MB), so a polled or recurring query on `entries` must be served by an index. `entries` and `tags` are vacuumed at 2% dead rows, not the default 20% (migration 0029): an index-only scan reads the heap for every page the visibility map does not mark all-visible, and at 20% the table went weeks between vacuums and the counts fell back to full scans.
- **Tag counts:** `tag_stats` (the dashboard's tag list, the health page's tag count) is a view over `tag_context_counts`, which holds, per tag and context, how many entries carry the tag, counting entries neither deleted nor archived. Triggers on `tags` and `entries` (migration 0033) add or take away one as a tag is added, removed or renamed, and as its entry is deleted, restored, archived, unarchived or given another context, so every writer is covered, the machines' sync and raw SQL included. A tag trigger takes a share lock on its entry, so a change to that entry in flight is read as committed. `SELECT tag_counts_recount();` rebuilds the counts from the tables under a share lock.
- **Dialog mark:** `entries.in_dialog` marks the entries the dashboard's dialog view shows: an entry carrying a dialog tag (`ccdialog`, `teamcomms-dialog`, `shared-dialog`) that is no peer echo and no TeamComms transcript copy of a message a broker projection shows, an archived or trashed projection included. The database keeps it (migration 0034): `entry_in_dialog()` is the rule; a trigger before an entry is written sets the mark from it whatever the writer sends; a trigger after a dialog tag is added, removed or changed sets its entry's mark and, for a projection's tag, the marks of the entries carrying its message. The view's indexes (migration 0035) cover only marked entries that are not deleted: by modified time with id and status, so its counts read the index alone; by client, model and machine with modified time; and, for the people filter, the few carrying a people map. A new dialog tag is added to `entry_in_dialog()` in a migration. `SELECT entries_in_dialog_refresh();` sets every mark from the rule again and returns how many changed.
- **Django settings:** `tjai_project/settings/base.py` (split settings dir)
- **Static files:** `tjai_app/static/tjai/` → served via Apache Alias at `/tjai/static/`
- **Python:** version requested in `.python-version` (series floor), provisioned by uv; see [Python Environment](python-environment.md)
- **Web server:** gunicorn on port 8002, managed by systemd (`deploy/tjai-gunicorn.service`), runs as `www-data`
- **MCP server:** standalone FastMCP/ASGI service on port 8003, managed by systemd (`deploy/tjai-mcp-asgi.service`), runs as `www-data`
- **Action agent:** managed by supervisord (`deploy/supervisord.conf`), runs as `admin`; supervisord itself runs under systemd (`deploy/tjai-supervisord.service`)
- **Gunicorn py-spy watchdog:** systemd service (`deploy/tjai-gunicorn-pyspy-watchdog.service`, `scripts/gunicorn_pyspy_watchdog.py`)

MCP operations are documented in `docs/mcp.md`.

## Deploying

```bash
cd /home/admin/github/tjai
./deploy/update_from_dev.sh
```

This rsyncs code to `/var/www/tjai/` (excludes `data/`), installs requirements, runs migrations, collectstatic, reloads gunicorn, restarts the MCP ASGI and Telegram bot services, and schedules a graceful action-agent restart (the agent finishes any in-progress action, exits, and supervisord restarts it on the new code).

## Django Commands (Production)

```bash
source /var/www/tjai/.venv/bin/activate
cd /var/www/tjai
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser
```

## Django Commands (Dev Tree)

The dev tree has no `.env`. Django needs `DJANGO_DATABASE_URL` from production's `.env` (which uses `KEY=VALUE` without `export`):

```bash
set -a && source /var/www/tjai/.env && set +a
cd /home/admin/github/tjai
.venv/bin/python manage.py makemigrations tjai_app --name <name>
.venv/bin/python manage.py migrate
```

## Web Endpoints

### Pages

| Path | Description |
|------|-------------|
| `/tjai/` | Public landing page |
| `/tjai/login/` | Authentication |
| `/tjai/oauth-approve/<request>/` | Approve or deny an MCP client's OAuth sign-in; staff only; see [MCP Server](mcp.md#oauth) |
| `/tjai/dashboard/` | Dashboard — entry list, filtering by kind/context/tags/status; see [Dashboard](dashboard.md) |
| `/tjai/entry/` | Entry detail with human-readable data display |
| `/tjai/diary/` | Diary page; `?tag=` lists the days carrying a tag; see [Diary](diary.md) |
| `/tjai/inflight/`, `/tjai/inflight/<entry_id>/` | Inflight todos: frame content of Capcom's inflight view (`?embed=1`); bare visits redirect to `/tjai/capcom/?view=inflight`; see [Inflight Todos](inflight.md) |
| `/tjai/poke/`, `/tjai/poke/<entry_id>/` | Shared attention and Keep records; item URLs open the selected poke in Capcom. Browser POST actions and MCP use one writer; see [Poke](poke.md) |
| `/tjai/versions/` | Recent entry changes across all entries; see [Entry Versions](versions.md) |
| `/tjai/captures/` | Images stashed from mail by the Gmail add-on, newest first, a public read; delete for a login; see [Add-ons](addons.md#stash-images-captures) |
| `/tjai/synopsis/` | Daily synopsis (Today in History) |
| `/tjai/this-week/` | Current in-progress workweek (Sat–Fri), one row per day |
| `/tjai/weekly/` | Index of past workweek entries (reverse chronological) |
| `/tjai/workday/<yyyymmdd>/` | Workday entry get-or-create; redirects to entry detail |
| `/tjai/workweek/<yyyymmdd>/` | Single workweek entry — topical summary assembled from Sat–Fri workday entries |
| `/tjai/assessment/` | AI assessment reports |
| `/tjai/goals/` | Goals browser |
| `/tjai/git/` | Git activity |
| `/tjai/dev/` | Development activity |
| `/tjai/picks/` | AI-curated news picks triage |
| `/tjai/rss/` | RSS reader with source-grouped triage |
| `/tjai/readme/` | Reading list (items tagged :readme) |
| `/tjai/research/` | Research queue with agent status |
| `/tjai/research/studies/` | Subagent reports for a research topic |
| `/tjai/research-list/` | Research list |
| `/tjai/research-detail/` | Research detail |
| `/tjai/system/` | System health monitoring dashboard |
| `/tjai/agent-log/` | Action agent execution log |
| `/tjai/agent-queue/` | Action agent queue |
| `/tjai/context/<name>/` | Browse entries in a context |
| `/tjai/tag/<name>/` | Browse entries with a tag |
| `/tjai/kind/<name>/` | Browse entries by type |
| `/tjai/poetry/author/<name>/` | Entries by poetry author |
| `/tjai/relate/<uuid>/` | Relate-to picker, opened from the entry edit panel |
| `/tjai/p/<entry>/`, `/tjai/p/context/<name>/` | Public entry and context pages (no auth) |
| `/tjai/m/` | Telegram Mini App |
| `/tjai/mcp/` | MCP server for AI assistants, proxied to standalone ASGI service |

### API

| Path | Auth | Description |
|------|------|-------------|
| `/tjai/api/health` | — | Health check |
| `/tjai/api/sync/push` | REST bearer | Push dirty entries from client |
| `/tjai/api/sync/pull` | REST bearer | Pull updates (paginated, 500/batch) |
| `/tjai/api/worker/poll` | REST bearer | Claim remote-worker jobs |
| `/tjai/api/worker/result` | REST bearer | Complete remote-worker jobs |
| `/tjai/api/work/*` | REST bearer | Submit, inspect, and dispose of external work |
| `/tjai/api/bulk-import` | Bearer | Bulk import bookmarks |
| `/tjai/api/add-bookmark` | Bearer | Single bookmark (Chrome extension) |
| `/tjai/api/add-journal` | Bearer | Journal entry (Gmail add-on) |
| `/tjai/api/add-entry` | Bearer | Generic entry from external sources |
| `/tjai/api/add-capture` | Bearer | Multipart image stash from the Gmail add-on |
| `/tjai/capture/<uuid>/<file>` | Public | One stashed image |
| `/tjai/api/capture/<uuid>/delete` | Session | Delete a capture: files and entry |
| `/tjai/api/capture/<uuid>/file/<file>/delete` | Session | Delete one image of a capture |
| `/tjai/api/log` | Bearer | Write to AppLog from external sources |
| `/tjai/api/kozy-chat` | Bearer | KozyKorner persistent chat |
| `/tjai/api/dialog` | Bearer | Claude Code dialog turns GET/POST |
| `/tjai/api/dialog/daily-counts` | Session | Daily dialog turn counts |
| `/tjai/api/entry/create` | Session | Create entry, returns UUID |
| `/tjai/api/inflight/list`, `/tjai/api/inflight/<id>/state`, `/tjai/api/inflight/<id>/item` | Session | Inflight todos: list, polled state, item actions (done, reopen, add) |
| `/tjai/api/tg-auth` | Telegram initData | Create session for the Telegram Mini App |
| `/tjai/api/command` | REST bearer or session | Server commands (sysconfig) |

The REST bearer is `TJAI_API_KEY`, whose server-side value is stored in
`SysConfig.gmail_addon_api_key`. Direct, unproxied loopback calls are trusted so
same-host services can use the control plane without routing a secret through
their local process configuration. Apache-proxied requests are never treated as
loopback because they carry `X-Forwarded-For`.

## Application Logging

The action agent and subsystems log to stdout (supervisord) and the database (AppLog table).

- `DbLogHandler` (`tjai_app/db_log_handler.py`) — Python `logging.Handler` writing to AppLog model
- `action_runner` configures a logger with `DbLogHandler` (DB) + `StreamHandler` (stdout)
- **Web UI:** `/tjai/agent-log/` — filterable by level, auto-refreshes
- **API:** `/tjai/api/agent-log?limit=200&level=ERROR`
- **AppLog fields:** `source`, `timestamp`, `level`, `levelname`, `message`, `extra_data` (JSON)

**Files:** `tjai_app/db_log_handler.py`, `tjai_app/models.py` (AppLog), `tjai_app/views.py`, `tjai_app/templates/tjai_app/agent_log.html`

## System Health Monitoring

Real-time dashboard at `/tjai/system/` with auto-refresh.

**Monitors:** system (uptime, load, memory, disk), PostgreSQL (connections, cache hit, DB size — cache hit is computed over the trailing 24h of counter samples stored in SysConfig `pg_cache_hit_samples`, not the cumulative `pg_stat_database` ratio, so it recovers promptly after a postgres restart's cold reads), tjai (entry counts, agent status, action schedules with real-time tracking), TJAI-launched Codex subscription usage (24h/7d tokens, per-action averages, timeouts, and missing reports), backups (freshness, file presence, dump size), web apps (epic-devcloud endpoint probes), processes (Apache, CloudWatch, agents), CloudWatch (24h CPU, memory/swap/disk trends).

Codex accounting is process-level and forward-looking. Each TJAI-launched subscription Codex process writes one `source=llm_usage`, `event=llm_usage` AppLog row. A missing Codex token footer is recorded as `usage_reported=false`, not zero. Interactive Codex sessions and API-billed providers are outside this accounting block.

**Health banner:** Green (normal), Yellow (load > 2x CPUs, memory < 20%, disk > 80%, swap > 20%, backup > 1 day), Red (load > 3x CPUs, memory < 10%, disk > 90%, swap > 50%, agents down, no backups).

**Red items are messaged to the host's live LLM sessions** ([LLM communications](llm-communications.md)): one
peer message to the `host:<location_name>` group when an item turns red, then one every 24 hours while it stays red;
yellow and clearing send nothing. Several items due at once go in one message. An item is known across runs by its
text less its numbers, and one that clears is forgotten, so its next turn to red is said at once. With no live
session on the host nothing is marked sent and the next run tries again. The sender is the script's own registration
(`tjai health`, client `script`, kept offline so it is never listed as a peer); when each item was last sent is
SysConfig `system_health_llm_alarms`.

`system_health.py` writes to SysConfig (`system_health_data` JSON, `system_health_status` color). Agent execution tracked via SysConfig keys, written by `action_runner.py` and `agent_complete.py`.

**Files:** `scripts/system_health.py`, `scripts/agent_complete.py`, `tjai_app/templates/tjai_app/system_health.html`, `tjai_app/views.py`

## Server Backups

Automated daily backup to `~/tjai-backups/server/YYYY-MM-DD/`, pushed to Dropbox via rclone into the Archive
(`dropbox:Archive/tjai-backups/server`), which no Mac syncs to its disk, like the etaverse file backups below.
ec2dev keeps the newest eight days, the newest backup and the trailing week the health checks compare it
with; older days move to the Archive (`rclone move`: uploaded where missing, compared by hash, then removed here).
Each rclone write holds the host's Dropbox write gate, an exclusive `flock` on `~/.dropbox-writes.lock` that every
Dropbox writer on ec2dev takes (tjrepo `computers/ec2server/README.md` § Dropbox behaviour that shapes both tools),
waiting up to 50 minutes for it, and retries patiently: Dropbox refuses overlapping writes to one account.

| Item | Filename | Source |
|------|----------|--------|
| PostgreSQL | `tjai-db.sql.gz`, `corun-db.sql.gz`, `swf-remote-db.sql.gz`, `etaverse-db.sql.gz`, `primus-db.sql.gz`, `pax-eden-db.sql.gz` | `pg_dump`, gzip |
| Production secrets | `env-www.env` | `/var/www/tjai/.env` |
| Personal API keys | `env-home.env` | `~/.env` |
| App env files | `env-corun.env`, `env-swf-remote.env`, `env-etaverse.env`, `env-primus.env`, `env-pax-eden.env` | Production env files used to read database credentials |
| Data files | `data/` | `/var/www/tjai/data/` |
| Apache config | `etaverse.conf` | `/etc/apache2/sites-enabled/etaverse.conf` |

Runs overnight as a tjai action (`trigger=overnight`, `interval_hours=24`). Health page monitors freshness and completeness. Backup runs around 09:00 UTC — changes after that are not covered until the next day.

**Etaverse files** are backed up apart, not in the dated folders, by `etaverse/scripts/backup_assets.py` at
05:30 ET (`scripts/cron/crontab`): every file of the asset store (its directory, less the deploy's versioned
links) to `dropbox:Archive/etaverse-assets`, the etaverse data area to `dropbox:Archive/etaverse-data`, and the
StudioMax ingress `/home/admin/receiving` to `dropbox:Archive/ec2dev-receiving`; never deleting there, and
keeping any copy a changed file replaces under `dropbox:Archive/etaverse-replaced/<date>/`
(etaverse/docs/inventory-store.md § Keeping). The health page's Backups section shows its last run from
`~/etaverse-asset-backup/status.json`, and a failed run is red. With the night's `etaverse-db.sql.gz` it restores
the store.

**Primus's texture and art files** (`/home/admin/primus-assets`) need no backup here: they are a one-way copy of
`~/Dropbox/Blender/textures/` and the art folders of `~/Dropbox/OS/`, pushed from the Macs, and Dropbox holds
the originals (tjrepo/primus/docs/TEXTURE_MANAGEMENT.md).

**File:** `scripts/backup.py`

### Restoration

**Full database restore** (nuclear option — replaces everything):

```bash
gunzip -c ~/tjai-backups/server/YYYY-MM-DD/tjai-db.sql.gz > /tmp/restore.sql
# Drop and recreate:
sudo -u postgres dropdb tjai
sudo -u postgres createdb tjai
sudo -u postgres psql tjai < /tmp/restore.sql
```

**Selective restore** (recover specific rows from a table):

1. Extract the dump:
   ```bash
   gunzip -c ~/tjai-backups/server/YYYY-MM-DD/tjai-db.sql.gz > /tmp/restore.sql
   ```

2. Find the COPY block for the table:
   ```bash
   grep -n 'COPY public.tablename' /tmp/restore.sql
   ```

3. Extract specific rows. The COPY format is tab-separated. Example — extract `system_health` rows from `applog` (source is column 2):
   ```bash
   # Extract COPY header
   awk '/^COPY public.applog/,/^\\\\.$/' /tmp/restore.sql | head -1 > /tmp/partial.sql
   # Extract matching rows
   awk -F'\t' '/^COPY public.applog/,/^\\\\.$/{if($2=="system_health") print}' /tmp/restore.sql >> /tmp/partial.sql
   # Add terminator
   echo '\\.' >> /tmp/partial.sql
   ```

4. Re-insert using Python (handles ID conflicts):
   ```python
   import psycopg, os
   conn = psycopg.connect(os.environ['DJANGO_DATABASE_URL'])
   cur = conn.cursor()
   with open('/tmp/partial.sql') as f:
       for line in f.readlines()[1:-1]:  # skip COPY header and terminator
           parts = line.strip().split('\t')
           cur.execute('INSERT INTO applog (...) VALUES (%s,...) ON CONFLICT (id) DO NOTHING', parts)
   conn.commit()
   ```

   Use `ON CONFLICT (id) DO NOTHING` to skip rows that already exist. Always validate with `conn.rollback()` before committing.

**Restoring other items:**

- **Secrets:** Copy `env-www.env` → `/var/www/tjai/.env`, `env-home.env` → `~/.env`
- **Data files:** Copy `data/` → `/var/www/tjai/data/`
- **Apache config:** Copy `etaverse.conf` → `/etc/apache2/sites-enabled/`, then `sudo systemctl reload apache2`

### Applog cleanup

The action agent automatically prunes `action_agent` and `system_health` log entries older than 7 days (runs hourly in the main loop). Other sources, e.g. `health_digest` and `llm_usage`, are preserved indefinitely.

## Personal Scroll topics

Only the personal site's superuser can see or edit the topic index.
The scheduled reviewer and assistants classify dialog. The reader can
assign or exclude individual turns. A turn belongs to a topic through
a curated interval, a registered artifact or a reader assignment.
Existing keyword matches alone no longer count. The old keyword observer
has been retired. Keep private topic names and source data out of the repo.

### Personal Scroll curation

The `curate_dialog` management command reviews exchanges in the private
dialog. With no mode flag it reports the backlog and the size of the next
batch locally. `--dry-run` calls the model and rolls back the proposed writes.
`--apply` commits each successful batch. Both modes use the metered
`deepseek-flash` account used for daily assessment, without tools. Run
from the deployed directory under the same lock as the scheduled job.

```sh
flock -n /tmp/curate_dialog.lock .venv/bin/python manage.py curate_dialog --days 7
```

Cron runs the command with `--apply --limit 2` every 15 minutes outside
02:00–04:30 Eastern. The call budget is adjustable. When work exceeds the
budget the scheduler reserves a slot for the oldest work and rotates failed
attempts. A quiet run makes no model calls.

`--session` narrows the command to a named or native session. `--days` sets
the initial discovery window (default seven days). The first scheduled pass
includes the earlier reviewer's starting window and rechecks legacy excerpt
reviews. Subsequent passes also use arrival time to recover changed dialog.
Outstanding exchanges stay in DialogWork across runs even after the window
moves forward. A final event makes an exchange eligible immediately. Otherwise
the scheduler waits for six minutes of quiet.

The reviewer reads eligible personal text in sections. Progress includes a
source signature and a section offset. DialogReview is written only after
the last section. A changed signature restarts review. A truncated response
leaves that section pending and increases output capacity for the retry.
The call runs outside the database transaction. Under the topic lock, the
writer checks revisions and preserves existing intervals, corrections, tags
and product titles. Use substantive discussion for intervals and individual
tags or products for standalone decisions and reports. Keep titles concise.

Peer text, imported team traffic and unattended jobs are excluded. Suspected
credentials are withheld. The reviewer selects numbered references and the
server checks the original destinations locally. The command logs counts
and records failure classes in AppLog. DialogRun stores counts including
cached and uncached token usage.

### Scroll health and delivery

Health is private to the operator. It shows recorder check-ins, queued prompts,
last dialog and write times, outstanding reviews and reported model usage
over the previous day. The cost range uses Flash peak and off-peak rates.

When a session restarts, Scroll updates an unsent draft and the remembered
destination to the unique live session of the same name on the same host.
It checks again at Send in case the session restarted after the last poll.
If there is no unique replacement, choose a live session in the picker.
A recorded prompt stays with its native session until claimed or cancelled.
Individual network attempts can time out. Retry the same draft to recover
its receipt. Cancellation is available until dispatch.

Each recorder host runs `computers/common/recover_dialog.py` from tjconfig
at startup and every minute with the hooks' environment. It resumes local
jobs and sends aggregate counts to `/tjai/api/dialog/recorder`. An empty queue
does not prove a client produced a Stop event. Compare source and last-write
times if a session appears behind. Live Scroll checks the loaded records by
revision and shows a link for earlier updates outside the loaded page.

Select a topic for its history and links across sessions. Browse topics
includes work outside the plotted window. On the Artifacts line, the clock
and A↓Z sort topic rows by recent activity or name. The list with arrows
restores manual order. Drag to a line between rows to set the order.
An indented line inserts into that parent's subtopics. A full-width line
places a topic at the top level. TJAI saves each sibling list independently.

Drop directly on a top-level name to move a leaf under it. Drop a subtopic
on another subtopic's name to confirm a merge. Drop on a dialog turn to
assign the topic to it.

The red × asks for confirmation. Deleting a subtopic folds its material
into the parent. Move any children before deleting a top-level topic.
Retired names remain reserved. The source dialog and tags are preserved.
