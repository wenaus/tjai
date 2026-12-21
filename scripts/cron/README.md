# Cron Jobs

Scheduled jobs for the tjai ec2dev server. All run under the `admin` user crontab.

## Install

```bash
crontab /home/admin/github/tjai/scripts/cron/crontab
```

## Jobs

| Schedule | Script | Description |
|----------|--------|-------------|
| Every minute | `manage.py observe_dialog --incremental --known-only` | Local links to known topics and heading tags |
| Every 15 minutes except 02:00–04:30 Eastern | `manage.py curate_dialog --apply --limit 2` | Review new personal exchanges for Scroll. At most two model calls per run |
| Every 30 min | `git_pull_repos.sh` | Pull every repo in `~/github`. swf-* repos auto-checkout highest `infra/baseline-vNN` branch |
| Every 5 min | `git_pull_repos.sh swf-only` | Pull swf-* repos only; this machine collaborates with live swf development and must not run 30-min-stale swf software |
| Every 10 min | `/var/www/corun-ai/scripts/sync_users.sh` | Sync user accounts from swf-remote to corun-ai (corun-ai script, scheduled from this crontab) |
| Daily 02:30 | `refresh_git_daily.py` | Heal empty `data/git_daily/<date>.md` files from prior days |
| Daily 03:10 | `refresh_git_weekly_loc.py` | Regenerate `data/git_weekly_loc.json`, the weekly lines-added-by-project data for the git page chart |
| Daily 03:00 | `../section_dev.py` | Generate dev activity data (upstream repo commits and PRs) |
| Daily 03:30 | `purge_old_versions.py` | Purge entry versions older than 30 days, keeping min 10 most recent per entry |
| Daily 03:45 | `prune_logs_and_digests.py` | Prune applog rows (info >7d, error >14d) and health-digest files (>7d) |
| Daily 04:00 | `cleanup_claude_sessions.sh` | Purge Claude Code session files (tool-results, debug, file-history) older than 2 days |
| Daily 05:30 | `/var/www/etaverse/scripts/backup_assets.py` | Mirror the Etaverse asset store's files to `dropbox:Archive/etaverse-assets` with rclone, new files only (etaverse script, scheduled from this crontab); outcome in `~/etaverse-asset-backup/status.json`, shown on the health page |
| Every 5 min | `tjrepo/etaverse/scripts/register_designs.py` | Register design folders that are new or changed and mark gone ones absent (primus `docs/DESIGNS.md` § Registration) |
| :07 and :37 | `primus manage.py catalog_flush` | Write changed Primus catalog records to their repository and push them (primus `docs/ASSET_CATALOG.md`; line added by primus `deploy/catalog_records.sh`) |
| Daily 08:30 UTC | `tjrepo/primus-grids/dropbox_archive.py receiving run --go` | Move `~/receiving` entries untouched for 7 days to the Dropbox archive (`primus-grids/STORAGE.md` § ec2dev's receiving); 03:30 EST, 04:30 EDT |
| Every 5 min | `primus manage.py etaverse_sync` | Read Etaverse's catalog (realms, places, etas, vehicles) into Primus (primus `docs/ASSET_CATALOG.md`; line added by primus `deploy/etaverse_sync.sh`) |
| Hourly :17 | `primus manage.py catalog_scripts` | Keep the versions of the repository's library scripts in the Primus catalog (primus `docs/ASSET_CATALOG.md` § Contents; line added by primus `deploy/catalog_ci.sh`) |
| Every 10 min | `primus manage.py catalog_ci` | Review each script change against the requirements of what it reaches (primus `docs/ASSET_CATALOG.md` § Requirements; line added by primus `deploy/catalog_ci.sh`) |

## Adding a new job

1. Create the script in this directory
2. Add it to the `crontab` file
3. Update this table
4. Install: `crontab /home/admin/github/tjai/scripts/cron/crontab`
