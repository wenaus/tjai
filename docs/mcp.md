# MCP Server

Peer-session tools (`list_sessions`, `send_message`, `get_messages`,
`acknowledge_message` and receiver lifecycle tools) are documented in
[LLM communications](llm-communications.md). Receiver waits are finite async
JSON calls, up to 25 seconds, and retain the transport policy below.

tjai exposes a remote MCP endpoint at:

```text
https://etaverse.com/tjai/mcp/
```

The endpoint is for personal MCP clients such as Claude Code and local tooling,
which send a fixed bearer token. Clients that can only sign in with OAuth, such
as ChatGPT's connectors, use the [OAuth endpoint](#oauth)
`https://etaverse.com/tjai/mcp-oauth`, which serves the same tools.

> **Scope.** This document describes the MCP server tjai *exposes* — its tools,
> transport, auth, and deployment. A separate, read-only **Postgres MCP** that
> Claude Code uses to query the database directly (bypassing the ORM/REST layer)
> is described in [Related: Direct Database MCP](#related-direct-database-mcp)
> below.

## Architecture

MCP is served by a standalone ASGI process, separate from the main Django web
pool:

```text
client
  -> Apache /tjai/mcp/
  -> 127.0.0.1:8003
  -> tjai-mcp-asgi.service
  -> uvicorn tjai_project.mcp_asgi:application
  -> FastMCP from the official mcp Python SDK
  -> tjai_app.mcp tool functions
  -> tjai_app.services / Django ORM / PostgreSQL
```

The main web app remains:

```text
Apache /tjai/
  -> 127.0.0.1:8002
  -> tjai-gunicorn.service
  -> tjai_project.wsgi_subpath:application
```

This split is deliberate. MCP bugs or long-running client behavior must not be
able to consume the gunicorn workers that serve the web UI and REST API.

## Tools

Tools are registered in `tjai_app/mcp.py`:

- Read: `get_server_instructions`, `get_calendar`, `get_profile`,
  `get_ai_guidance`, `list_contexts`, `get_todos`, `get_todo_bangs`, `get_pokes`,
  `get_memories`,
  `get_dialog`, `list_dialog_topics`, `get_logs`, `get_capcom`, `get_bookmarks`, `search_entries`,
  `get_named_entries`, `get_entry`, `get_entry_by_entry_id`, `get_goal`,
  `get_relations`, `get_relation_graph`, `get_entry_versions`
- Write: `record_dialog`, `tag_dialog_turn`, `curate_dialog_interval`, `register_dialog_artifacts`, `create_entry`, `edit_entry`, `edit_entry_metadata`,
  `replace_entry_content`, `replace_text_in_entry`, `inflight_item`, `save_poke`, `poke_action`,
  `replace_section_in_entry`, `append_entry_content`, `copy_calendar_entry`,
  `change_entry_kind`, `delete_entry`, `create_goal`, `create_relation`,
  `edit_relation`, `delete_relation`, `restore_version`
- Execute: `run_action`

`get_pokes`, `save_poke` and `poke_action` expose the shared short decisions,
reviews and retained proposals described in [Poke](poke.md). Writes require
the current item revision. Responses include the complete item URL used when
drawing attention to it; a link to the overall list does not identify a poke.

The startup tools `get_profile` and `get_ai_guidance` return size-bounded
pages with a 12,000-character budget per response; clients follow
`next_offset` until `complete` is true.

### Recording dialog

`record_dialog` records one authorized, user-visible user or assistant message.
Both MCP endpoints expose it through the same registry. The OAuth endpoint
retains its existing access-token, resource and scope checks; the fixed-token
endpoint retains its bearer check. The tool accepts no account, credential,
context or tag override.

Required arguments are `content`, `role` (`user` or `assistant`), `client`,
`hostname`, `session_id`, `source_id`, and `timestamp`. Identity fields must be
nonblank strings; `source_id` is at most 512 characters. `timestamp` is the
original message time in ISO format with a timezone. Optional provenance fields
are `model`, `model_provider`, `reasoning_effort` (a configuration label), and
`project_path`. Unknown optional metadata should be omitted.

```json
{
  "content": "Synthetic visible assistant message.",
  "role": "assistant",
  "client": "chatgpt",
  "hostname": "chatgpt-cloud",
  "session_id": "example-conversation",
  "source_id": "example-message",
  "timestamp": "2026-10-10T09:00:00Z"
}
```

The shared `tjai_app/dialog.py::record_dialog` function also serves
`POST /tjai/api/dialog`. It preserves `kind=memory`, the `co-code` context,
`ccdialog` tag, `is_dirty=0`, metadata, original creation time and ingestion
modification time. A stable UUID uses hostname, client, session, role and
source ID. A retry returns the original entry ID without changing its content,
timestamps or tags; equal text with distinct source IDs creates distinct turns.
The response is `{"status": "ok", "entry_id": "..."}`. Invalid inputs return an
error; the REST endpoint uses HTTP 400. Existing hooks can continue omitting
source IDs or timestamps and retain their metadata and attribution behavior.

The MCP tool records text only. Hidden reasoning, system/developer instructions,
tool calls and tool results must never be submitted. Adding the tool does not
enable standing recording or authorize a history upload. Clients must obtain
recording authorization and use actual source IDs and timestamps.

After an authorized deployment using `deploy/update_from_dev.sh`, refresh the
cloud connector's tool catalog and confirm `record_dialog` appears in
`tools/list`. No migration or credential change is needed for this tool.

### Compact startup reads

`yo. boot` loads the full profile, applicable guidance and machine rules.
When switching projects after boot, use
`get_ai_guidance(context="swf", audience="openai", include_general=False)`
to load the project rules without repeating general guidance. Follow every
page. A context is required when `include_general` is false; omit
`location_name` when that machine's rules have already been loaded.
Use `get_todos(status="inflight", summary_only=True)` for the activity index:
every matching activity as one text line with its entry_id, context, open
and priority counts and title. Use `get_pokes(summary_only=True)` for the
open pokes: one line each with group, title, owner and item URL. Read the
assigned activity in full to obtain its Live list and Refs, and a poke in
full before acting on it. The default todo and poke responses remain
unchanged.

`get_entry` and `get_entry_by_entry_id` accept `heading`, `level` and
`occurrence`. A heading read returns the complete Markdown section,
including its heading and nested sections, up to the next heading at the
same or higher level. It uses the same heading parser as surgical section
writes; fenced code headings are ignored. Missing or ambiguous headings
return an error. Omitting these arguments returns the full entry.

For the daily health review, read
`get_entry_by_entry_id(entry_id="daily-YYYY-MM-DD",
heading="Health Assessment", level=2)` instead of the complete synopsis.
If that section is not yet available, report that fact. Fetch prior dialog
when the current task requires continuity.

MCP results may contain the same JSON in `content` and `structuredContent`.
Print one decoded result when composing tool calls. Inspect only the
needed tool's parameters during discovery. Server-wide instructions are
kept concise because some clients repeat them in each tool description.

### Codex session bootstrap

`scripts/session_bootstrap.py` composes those existing MCP reads for the
`yo. boot` protocol. It acquires the complete profile first, follows every
guidance page for the host's project and `tjai`, and emits each shared entry
once. Only the first context requests general guidance and machine facts;
later contexts use `include_general=False`. Conflicting copies of an entry
and non-forward cursors produce an error. Machine facts remain complete.
SWF sessions also read workspace guidance.

Supplementary reads supply the host project's inflight activity index, the
latest daily Health Assessment section and online peer identities. The activity
index is the server's `summary_only=True` text, emitted as returned; activity
bodies and their Refs are read when that activity
is assigned. Health is requested by heading, not downloaded as a full synopsis.
Supplementary read failures are reported in the packet, except receiver or
directory failures, which block readiness. `CODEX_THREAD_ID` or `--native-id`
identifies the current session; a pull-only registration is not a native
receiver. The packet has a 52,000-character ceiling; it is never silently
truncated. `--measure` prints section sizes after the same reads.

The shared Codex SessionStart hook supplies the command. Peer registration,
reception and dialog recording retain their existing paths. Prior dialog is
retrieved on demand for the relevant host or activity.

### Date filters

`get_dialog`, `get_memories`, `get_bookmarks`, `search_entries`, and `get_logs`
share `tj/date_utils.py::parse_date_filter` for `start_date` and `end_date`;
`get_capcom` uses it for `since`.

Accepted forms are `YYYYMMDD`, `YYYY-MM-DD`, ISO timestamps such as
`2026-09-10T17:08:00Z` or `2026-09-10T13:08:00-04:00`, and relative dates:
`today`, `yesterday`, `last week`, weekday names or three-letter abbreviations,
`3d` / `3 days ago`, and `2h` / `2 hours ago`. ISO timestamps accept `T` or `t`
or a space between date and time, `Z` or `z` for UTC, numeric offsets, and
fractional seconds. Surrounding whitespace is ignored.

Explicit offsets determine the instant. Dates and timestamps without offsets
use the configured application timezone (normally Eastern Time). Date-only
lower bounds use 00:00:00 and upper bounds use 23:59:59, inclusive. Explicit
timestamps and hour-relative values retain their time for either bound.
Day-relative values and weekdays use day boundaries. An omitted upper bound
does not restrict the range. `get_calendar` uses a separate calendar-day parser.

## Transport Policy

tjai MCP is finite JSON request/response only:

- `POST` only.
- `GET`, `DELETE`, `OPTIONS`, and other methods are rejected with HTTP 405.
- Clients may send `Accept: application/json, text/event-stream`, as required
  by streamable HTTP MCP clients. FastMCP is configured to answer with JSON.
- Server-pushed MCP event streams are not used operationally.
- FastMCP is configured with `stateless_http=True` and `json_response=True`.
- FastMCP validates the Host header against a `TransportSecuritySettings`
  allow-list built from Django `ALLOWED_HOSTS` plus localhost forms.
- An HTTP 202 response from FastMCP is normal and not a sign that SSE has
  returned. The MCP streamable-HTTP transport returns 202 for client-to-server
  notification frames such as `notifications/initialized` (the no-op
  acknowledgement that follows a successful `initialize` handshake). Each fresh
  client session produces one such 202 immediately after its first 200. This is
  request/response, not a server-pushed event stream.

The useful MCP surface is:

- `initialize`
- `tools/list`
- `tools/call`

There is no operational dependency on MCP subscriptions, resource-change
notifications, progress streams, or server-pushed events.

## Authentication

Every MCP request except `/health` requires:

```text
Authorization: Bearer <token>
```

The token is read from `SysConfig` key `mcp_bearer_token`. Missing token returns
401, invalid token returns 403, and missing server-side configuration returns
503. The token lookup retries once after closing stale database connections,
so a dropped Postgres socket does not wedge an ASGI worker. This applies to
`/tjai/mcp/` only; the OAuth endpoint below never accepts this token.

Rotate the token from production:

```bash
cd /var/www/tjai
.venv/bin/python manage.py shell -c "
import secrets, time
from tjai_app.models import SysConfig
tok = 'tjai_' + secrets.token_urlsafe(32)
SysConfig.objects.update_or_create(
    key='mcp_bearer_token',
    defaults={'value': tok, 'timestamp_modified': time.time()},
)
print(tok)
"
```

## OAuth

`https://etaverse.com/tjai/mcp-oauth` serves the same tools from the same
process to clients that cannot send a fixed token. ChatGPT's connectors take
OAuth or nothing. It accepts only access tokens issued by tjai's own
authorization server, so `/tjai/mcp/` and its token are unaffected. tjai is the
authorization server itself: the MCP SDK's handlers (`mcp.server.auth`) do the
protocol, `tjai_app/oauth.py` stores clients, grants and tokens in Postgres
(`oauth_clients`, `oauth_grants`, `oauth_tokens`), and approval is a page behind
tjai's login. No outside identity service is involved.

The flow, as a client sees it:

1. A request without a valid token, of any method, gets 401 with
   `WWW-Authenticate: Bearer resource_metadata="https://etaverse.com/.well-known/oauth-protected-resource/tjai/mcp-oauth", scope="tjai"`.
2. That protected-resource document (RFC 9728) names the issuer
   `https://etaverse.com/tjai/oauth`, whose metadata (RFC 8414) is at
   `/.well-known/oauth-authorization-server/tjai/oauth`.
3. The client registers itself at `/tjai/oauth/register` (RFC 7591). Only
   callbacks on `chatgpt.com`, `claude.ai` and `claude.com` are accepted, so a
   client registered by anyone can deliver a code only to one of those services.
4. `/tjai/oauth/authorize` takes an authorization-code request with PKCE (S256
   only) and sends the browser to `/tjai/oauth-approve/<request>/`, a Django page
   behind tjai's login. Only a staff account can approve; the request waits ten
   minutes. Approval returns the browser to the client's callback with a
   single-use code valid five minutes and `iss` (RFC 9207).
5. `/tjai/oauth/token` exchanges the code for an access token (one hour) and a
   refresh token (90 days). A refresh spends its refresh token and issues a new
   pair; a spent refresh token or a replayed code is refused, and a replayed code
   also withdraws the tokens its first exchange issued.
6. `/tjai/oauth/revoke` revokes a token and every token issued from the same
   approval.

Tokens are bound to the resource `https://etaverse.com/tjai/mcp-oauth`, with or
without a trailing slash; an authorization request naming another resource is
refused. Tokens are stored by SHA-256 only. Client secrets from registration
are stored as issued, as the SDK's client authentication compares them.

Connecting ChatGPT: turn on Developer mode (Settings → Apps → Advanced settings),
create an app with the URL `https://etaverse.com/tjai/mcp-oauth` and OAuth
authentication. ChatGPT registers itself; approve the request on the tjai page
that opens.

## Code Layout

- `tjai_app/mcp.py`: tool definitions and the `FastMCP` instance.
- `tjai_project/mcp_asgi.py`: ASGI entrypoint, auth guard, transport guard,
  `/health`, path normalization, and dispatch of the OAuth routes and endpoint.
- `tjai_app/oauth.py`, `tjai_app/oauth_models.py`: the authorization server
  behind the SDK's handlers, token check for `/tjai/mcp-oauth`, approval helpers.
- `tjai_app/views.py::oauth_approve`, `templates/tjai_app/oauth_approve.html`:
  the approve page.
- `deploy/tjai-mcp-asgi.service`: systemd unit for the MCP ASGI process.
- `deploy/update_from_dev.sh`: deploy script restart hook for MCP service and
  cleanup of the old `django-mcp-server` package.
- `requirements/base.txt`: depends on the official `mcp` Python SDK.

The old Django URL mount was removed from `tjai_project/urls.py`; `/mcp` should
not be served by the main Django/gunicorn app.

## Apache Routing

Apache must route MCP before the general `/tjai/` proxy:

```apache
ProxyPass /.well-known/oauth-protected-resource/tjai/ http://127.0.0.1:8003/.well-known/oauth-protected-resource/tjai/
ProxyPass /.well-known/oauth-authorization-server/tjai/ http://127.0.0.1:8003/.well-known/oauth-authorization-server/tjai/
ProxyPass /tjai/oauth/ http://127.0.0.1:8003/tjai/oauth/
ProxyPass /tjai/mcp-oauth http://127.0.0.1:8003/tjai/mcp-oauth
ProxyPass        /tjai/mcp/ http://127.0.0.1:8003/
ProxyPassReverse /tjai/mcp/ http://127.0.0.1:8003/
ProxyPass        /tjai/mcp  http://127.0.0.1:8003/
ProxyPassReverse /tjai/mcp  http://127.0.0.1:8003/
```

The OAuth paths keep their full path on the way to the MCP process, which
tells them apart from the fixed-token endpoint by it. The discovery documents
sit at the site root, as RFC 8414 and RFC 9728 place them for an issuer and a
resource with a path. The approve page `/tjai/oauth-approve/` is Django and
takes the general `/tjai/` proxy. The live config is repo-owned in
`tjrepo/ops/ec2dev/apache/sites-enabled/etaverse.conf`.

The general `/tjai/` proxy should continue to point to gunicorn on port 8002.

## Deployment

Install the service file when provisioning or migrating the host:

```bash
sudo cp /var/www/tjai/deploy/tjai-mcp-asgi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tjai-mcp-asgi
```

Normal app deploy:

```bash
cd /home/admin/github/tjrepo/tjai
./deploy/update_from_dev.sh
```

The deploy script:

1. Rsyncs source to `/var/www/tjai`.
2. Installs requirements when requirements changed.
3. Uninstalls `django-mcp-server` if it remains in the venv.
4. Runs migrations and collectstatic.
5. Reloads gunicorn.
6. Restarts `tjai-mcp-asgi` if the service exists.
7. Restarts the telegram bot and schedules a graceful action-agent restart
   via the `action_agent_restart_requested` SysConfig flag; the agent
   finishes any in-progress action before restarting.

## Verification

Local service health:

```bash
curl -s http://127.0.0.1:8003/health
```

Expected response:

```json
{"status": "ok"}
```

Transport guard checks:

```bash
curl -i http://127.0.0.1:8003/
curl -i -X POST -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  http://127.0.0.1:8003/
curl -i -X POST -H 'Accept: application/json' \
  -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  http://127.0.0.1:8003/
```

Expected statuses:

- unauthenticated `GET`: 405
- unauthenticated streamable HTTP `POST`: 401
- unauthenticated JSON-only `POST`: 401

Authenticated smoke test:

```bash
TOKEN='...'
curl -s -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Accept: application/json' \
  -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  http://127.0.0.1:8003/ | jq '.result.tools | length'
```

## Rollback

If the standalone MCP service fails, the safest immediate rollback is to remove
or disable the Apache `/tjai/mcp` proxy while leaving the main web app online:

```bash
sudo systemctl stop tjai-mcp-asgi
sudo systemctl reload apache2
```

Do not point `/tjai/mcp` back at gunicorn without reintroducing the failure mode
that originally let MCP consume the main web worker pool.

## Related: Direct Database MCP

Distinct from the MCP server tjai exposes, Claude Code clients also use a
read-only **Postgres MCP** to query the tjai database directly — schema
inspection, ad-hoc `SELECT`, and index/health analysis without going through the
Django ORM or REST layer:

```text
Claude Code
  -> postgres-mcp (--access-mode restricted)
  -> PostgreSQL (tjai database)
```

This is a generic third-party server (`postgres-mcp`, "Postgres MCP Pro"), not
tjai code, and a per-developer client tool rather than a deployed service. It is
read-only by policy. Tools it exposes: `execute_sql`, `list_schemas`,
`list_objects`, `get_object_details`, `explain_query`, `analyze_db_health`,
`analyze_query_indexes`, `analyze_workload_indexes`, `get_top_queries`.

### When to use it

The tjai MCP tools are the primary interface to tjai data; reach for them
first. The Postgres MCP is a read-only second-tier supplement, justified only
when the tjai tools genuinely cannot reach the data — schema inspection, ad-hoc
aggregation across many rows, or a table no tool exposes. Falling back to it
because a routine read has no tjai tool is a gap to close, not a habit to keep:
report it and add the tool rather than normalizing raw SQL. `get_logs` exists
for exactly this reason — log reads kept dropping to `execute_sql` against the
`applog` table because no tool exposed it.

Install and registration are in
[configuration.md → Database MCP](configuration.md#database-mcp-read-only-sql-access).

### Tagging individual turns in personal Scroll

Use `tag_dialog_turn(turn_id, tag)` with an exact recorded ID for material
worth retrieving across topics. Choose Status for a substantive report,
Design for weighing alternatives, Idea for a proposal, Decision for an
agreement or Guidance for reusable instructions. The observer picks up
explicit headings. Artifact follows registered sources. The reader can
correct a tag with the + on the turn. Reader exclusions take priority.

For Handoff, supply `notes` written for the reader and the next session.
Include the current state, what was checked, open work and where to resume.
Use a recorded prompt when the reply has yet to be recorded. Notes stay
collapsed in the private Scroll. Keep secrets and internal reasoning out.

### Choosing intervals in personal Scroll

When a discussion reaches a decision, explains a problem or produces substantial
work worth revisiting, read the neighboring turns with `get_dialog`. Ask what
someone would come back to learn. Routine changes, label corrections, incidental
mentions and status reports seldom qualify. Leave them unmarked.

Call `curate_dialog_interval` with a brief descriptive `title`, one to three
`topics` from `list_dialog_topics`, and the exact `first` and `last` turn IDs.
To end at the current prompt, supply your TJAI session UUID in `session_id`
instead of `last`. Keep the boundaries tight within one native session.
The minimum of two prompts and a reply is only a guard against isolated hits.
Reusing the first ID revises that interval. Reader exclusions take precedence.
The minute job can suggest search matches but cannot promote them to the plot.

Scroll supports one level of subtopics. In Edit, use Add subtopic for a
new subject or Move under for an existing one. Make top-level topic
detaches it again. In `list_dialog_topics`, a subtopic has a `parent_id`.
Choose the most specific topic for a discussion or artifact. Its parent
includes the same work automatically. The arrow beside a parent on the
plot reveals subtopics with material in the selected window.

### Curating references in personal Scroll

Use `list_dialog_topics()` to find topic names and IDs. Supply a topic to
inspect its references. When you have produced something worth returning to,
use `register_dialog_artifacts` as you compose the answer. Name the product,
decision or question in a title that makes sense without the surrounding
chat. Skip navigation, progress reports and incidental citations.

Pass your TJAI session UUID in `session_id` so the server can link to the
prompt before your answer has been recorded. If a peer message intervened,
provide the exact source turn instead. Each object in `items` gives
the exact HTTP(S) `url`, a descriptive `title`, and a `topics` list of names
or IDs. For a past exchange, supply its recorded `turn_id` on that item.
A cited assistant turn must contain the URL. Deliberately create missing
topics with `create_topics=true`. Never register credentials or signed URLs.

The tool saves up to 30 items atomically. Repeating a topic and destination
updates the title and source in place. A reader's rejected turn cannot be
reinstated by this tool. The operation is local to the personal site.
