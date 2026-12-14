# Mail filters

A mail filter is a defined Gmail search. When a message matching it is new,
TJAI sends each subscribed AI session one peer message listing the new
messages. A run that finds nothing new sends nothing, so a session is woken
only when there is mail to act on.

The search runs in the TJAI Gmail add-on, which holds the mailbox's read-only
Gmail access. TJAI holds no Gmail credential: it receives only the matching
messages' subject, sender, date, Gmail snippet and link, and stores only their
message ids.

## Definition

Filters are defined in sysconfig `mail_filters`, a JSON list:

```json
[{"name": "epic-ops",
  "query": "label:epic-ops in:inbox",
  "subscribers": [{"name": "swf-1", "host": "swf-testbed"}],
  "instructions": "Act per skill epic-ops-mail.",
  "enabled": true}]
```

| Field | Meaning |
|---|---|
| `name` | Unique filter name; it keys the filter's state and Capcom notices |
| `query` | Gmail search syntax, run as written |
| `subscribers` | TJAI sessions by name and host; a restarted session keeps its name |
| `instructions` | Optional text appended to each notice's first line |
| `enabled` | Default true; a disabled filter is neither run nor watched |

The definition is set with `POST /tjai/api/command` (`set_sysconfig`). The
add-on reads the enabled filters at each run, so a new
or changed filter needs no change to the add-on.

## Run

1. The add-on's timer (`runMailFilters`, every 15 minutes) reads
   `GET /tjai/api/mail-filters` and runs each query through the Gmail API:
   `users.messages.list`, every result page, then `users.messages.get` in
   metadata format for each match. Nothing is sent, labelled, archived or
   marked read.
2. It posts each filter's result to `POST /tjai/api/mail-filters/report`:
   `{name, ok, error?, messages: [{id, thread_id, subject, from, date_ms,
   snippet, link}]}`. A query that fails is posted as `ok: false` with its
   error.
3. TJAI (`tjai_app/mail_filters.py`) compares the matches with the ids
   already reported to each subscriber and messages each subscriber's online
   session about the new ones.

Both endpoints take the REST bearer (`gmail_addon_api_key`).

## What trips a filter

Reporting is tracked per subscriber and per Gmail message id, so a later
reply on a known thread trips the filter as a new message.

- A subscriber's first report is its baseline: the current matches are
  recorded as reported and nothing is sent.
- A match not yet reported is sent when the subscriber has an online session
  (the freshest online session with that name on that host), and recorded as
  reported only then. While the subscriber is offline the match waits, and
  each later run tries again.
- Reported ids that no longer match (a thread filed out of the inbox) are
  dropped, so the record holds the current matches only. A message that
  matches again later is new again.

## Notice

One TJAI peer message from the session `mail-filter` (host `ec2dev`, client
`tjai`), listing each new message: date and time in ET, sender, subject, the
Gmail snippet and the Gmail link. A notice longer than the 16,000-character
message bound is split across messages; no message is cut. The message id is
derived from the filter, the recipient and the message ids, so a retried
report sends no duplicate.

## Record and failures

- Every run is an AppLog row, source `mail-filter`, with its outcome:
  `baseline`, `checked` (nothing new), `delivered`, `waiting` (new mail for an
  offline subscriber) or `failed`.
- The filter's state is sysconfig `mail_filter_<name>_state`: the reported ids
  per subscriber, the last run, its outcome, the last success and the last
  error.
- A failed run raises a warning in Capcom (source `tjai-system`, one row per
  filter, `dedup_key` `mail-filter-<name>`), with the error as its detail.
- `scripts/mail_filter_watch.py`, the `mail-filter-watch` action every
  30 minutes under the wrangler, raises a warning on the same row when an
  enabled filter has not reported for 45 minutes (three runs).
- A warning is raised when a problem starts or changes, not on every run. The
  next successful run posts a recovery notice on the same row.

## Setup

1. Deploy TJAI (`deploy/update_from_dev.sh`).
2. Create the `mail-filter-watch` action: `kind=action`, data
   `{"entry_id": "mail-filter-watch", "trigger": "periodic",
   "interval_hours": 0.5, "mechanical_script": "mail_filter_watch.py",
   "runner": "wrangler"}`.
3. Set `mail_filters`.
4. Paste `gmail_addon/Code.gs` and `gmail_addon/appsscript.json` into the
   add-on's Apps Script project ([addons.md](addons.md)). The manifest adds
   the `script.scriptapp` scope, which timers need.
5. From the script editor, run `installMailFilterTrigger` once and grant the
   requested access. It replaces any earlier `runMailFilters` timer.

The first run is each subscriber's baseline. The run's outcome appears in
AppLog and in the state key.

## Files

- `tjai_app/mail_filters.py`: definitions, the decision (`plan`), reports,
  notices and the staleness check
- `api_mail_filters` and `api_mail_filter_report` in `tjai_app/views.py`
- `scripts/mail_filter_watch.py`: the staleness check's script
- `gmail_addon/Code.gs`: `installMailFilterTrigger`, `runMailFilters`
- `scripts/test_mail_filters.py`: definitions, baseline, trips, offline
  subscribers and notice text, without a database
- `scripts/test_gmail_addon_mail_filters.js`: the add-on's run against stubbed
  Gmail and TJAI calls
