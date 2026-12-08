#!/usr/bin/env python3
"""Collect system health metrics and write to sysconfig.

Reads system, PostgreSQL, process, and CloudWatch metrics.
Writes two sysconfig keys:
  system_health_status — "green", "yellow", or "red"
  system_health_data   — JSON with full metrics + timestamp
"""
import json
import logging
import os
import re
import socket
import sys
import time
import uuid
from pathlib import Path

import bootstrap  # noqa: F401 - Django setup

from django.db import connection
from django.db.models import Count
from tjai_app.dialog_context import DIALOG_CONTEXTS
from tjai_app.db_log_handler import DbLogHandler
from tjai_app.models import Entry, Context, TagStats, Machine, SysConfig, AppLog
from tjai_app.tjai_utils import safe_truncate

logger = logging.getLogger('system_health')
logger.setLevel(logging.INFO)
if not logger.handlers:
    _fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s',
                             datefmt='%Y-%m-%d %H:%M:%S')
    _db = DbLogHandler(source='system_health')
    _db.setFormatter(_fmt)
    logger.addHandler(_db)
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(_fmt)
    logger.addHandler(_sh)

INSTANCE_ID = 'i-0a5a34f8ccd4429df'
CWAGENT_HOST = socket.gethostname()


def collect_system():
    """Collect system metrics from /proc and os."""
    metrics = {}

    # Uptime
    with open('/proc/uptime') as f:
        uptime_sec = float(f.read().split()[0])
    metrics['uptime_days'] = round(uptime_sec / 86400, 1)

    # Load average
    with open('/proc/loadavg') as f:
        parts = f.read().split()
    metrics['load_1m'] = float(parts[0])
    metrics['load_5m'] = float(parts[1])
    metrics['load_15m'] = float(parts[2])

    # CPU count
    metrics['cpu_count'] = os.cpu_count() or 1

    # Memory from /proc/meminfo
    meminfo = {}
    with open('/proc/meminfo') as f:
        for line in f:
            kv = line.split(':')
            if len(kv) == 2:
                meminfo[kv[0].strip()] = int(kv[1].strip().split()[0])
    total_mb = meminfo.get('MemTotal', 0) / 1024
    available_mb = meminfo.get('MemAvailable', 0) / 1024
    swap_total_mb = meminfo.get('SwapTotal', 0) / 1024
    swap_used_mb = (meminfo.get('SwapTotal', 0) - meminfo.get('SwapFree', 0)) / 1024

    metrics['mem_total_mb'] = round(total_mb)
    metrics['mem_available_mb'] = round(available_mb)
    metrics['mem_available_pct'] = round(available_mb / total_mb * 100, 1) if total_mb else 0
    metrics['swap_total_mb'] = round(swap_total_mb)
    metrics['swap_used_mb'] = round(swap_used_mb)
    metrics['swap_used_pct'] = round(swap_used_mb / swap_total_mb * 100, 1) if swap_total_mb else 0

    # Disk usage
    st = os.statvfs('/')
    disk_total_gb = (st.f_frsize * st.f_blocks) / (1024 ** 3)
    disk_used_gb = (st.f_frsize * (st.f_blocks - st.f_bfree)) / (1024 ** 3)
    disk_used_pct = disk_used_gb / disk_total_gb * 100 if disk_total_gb else 0

    metrics['disk_total_gb'] = round(disk_total_gb, 1)
    metrics['disk_used_gb'] = round(disk_used_gb, 1)
    metrics['disk_used_pct'] = round(disk_used_pct, 1)

    return metrics


PG_CACHE_SAMPLES_KEY = 'pg_cache_hit_samples'
PG_CACHE_WINDOW_SEC = 24 * 3600


def windowed_cache_hit(blks_hit, blks_read):
    """Shared-buffers hit ratio over the last ~24h of counter samples.

    pg_stat_database counters are cumulative since stats reset, so the
    lifetime ratio recovers from a cold-read burst only by dilution and
    stays depressed for days after the burst has passed. Deltas between
    stored samples give the ratio for recent traffic instead. Returns
    None until a second sample exists.
    """
    now = time.time()
    row, _ = SysConfig.objects.get_or_create(
        key=PG_CACHE_SAMPLES_KEY,
        defaults={'value': '[]', 'timestamp_modified': now})
    try:
        samples = json.loads(row.value or '[]')
    except json.JSONDecodeError:
        samples = []
    # Counters lower than the last sample mean a stats reset (postgres
    # restart); history is incomparable with the new counters.
    if samples and blks_hit + blks_read < samples[-1][1] + samples[-1][2]:
        samples = []
    samples.append([now, blks_hit, blks_read])
    samples = [s for s in samples if s[0] >= now - PG_CACHE_WINDOW_SEC]
    row.value = json.dumps(samples)
    row.timestamp_modified = now
    row.save(update_fields=['value', 'timestamp_modified'])

    if len(samples) < 2:
        return None
    oldest = samples[0]
    d_hit = blks_hit - oldest[1]
    d_total = d_hit + (blks_read - oldest[2])
    if d_total <= 0:
        return 100.0
    return round(d_hit / d_total * 100, 2)


def collect_postgres():
    """Collect PostgreSQL stats via Django's DB connection."""
    metrics = {}

    with connection.cursor() as cur:
        # Database stats
        cur.execute("""
            SELECT numbackends, xact_commit, xact_rollback,
                   blks_read, blks_hit, tup_returned, tup_fetched,
                   tup_inserted, tup_updated, tup_deleted, deadlocks
            FROM pg_stat_database WHERE datname = 'tjai'
        """)
        row = cur.fetchone()
        if row:
            metrics['connections'] = row[0]
            metrics['xact_commit'] = row[1]
            metrics['xact_rollback'] = row[2]
            blks_read, blks_hit = row[3], row[4]
            total_blks = blks_read + blks_hit
            lifetime_ratio = round(blks_hit / total_blks * 100, 2) if total_blks else 100.0
            windowed = windowed_cache_hit(blks_hit, blks_read)
            metrics['cache_hit_ratio'] = lifetime_ratio if windowed is None else windowed
            metrics['cache_hit_ratio_lifetime'] = lifetime_ratio
            metrics['tup_returned'] = row[5]
            metrics['tup_fetched'] = row[6]
            metrics['tup_inserted'] = row[7]
            metrics['tup_updated'] = row[8]
            metrics['tup_deleted'] = row[9]
            metrics['deadlocks'] = row[10]

        # Database size
        cur.execute("SELECT pg_database_size('tjai')")
        db_size = cur.fetchone()[0]
        metrics['db_size_mb'] = round(db_size / (1024 * 1024), 1)

        # Space breakdown by category
        cur.execute("""
            SELECT relname, pg_total_relation_size(quote_ident(relname))
            FROM pg_stat_user_tables
        """)
        table_sizes = {r[0]: r[1] for r in cur.fetchall()}

        # Split entries table into dialog vs non-dialog. The split is a ratio, so
        # it is measured on a 5% page sample: pg_column_size(e.*) builds each
        # row whole, out-of-line content included, and over every row that read
        # the table's full 860 MB at each 30-minute collection.
        dialog_contexts = list(DIALOG_CONTEXTS)
        cur.execute("""
            SELECT
                COALESCE(SUM(pg_column_size(e.*)) FILTER (WHERE e.context = ANY(%s)), 0),
                COALESCE(SUM(pg_column_size(e.*)) FILTER (WHERE e.context IS NULL OR e.context <> ALL(%s)), 0)
            FROM entries e TABLESAMPLE SYSTEM (5)
            WHERE e.deleted_at IS NULL
        """, [dialog_contexts, dialog_contexts])
        dialog_bytes, entries_bytes = cur.fetchone()

        entries_total = table_sizes.get('entries', 0)
        # Ratio to apportion the full table size (includes indexes, toast)
        row_total = dialog_bytes + entries_bytes
        if row_total > 0:
            dialog_size = int(entries_total * dialog_bytes / row_total)
            entries_size = entries_total - dialog_size
        else:
            dialog_size = 0
            entries_size = entries_total

        applog_size = table_sizes.get('applog', 0)
        versions_size = table_sizes.get('entry_versions', 0)
        other_size = db_size - applog_size - entries_total - versions_size

        metrics['space_breakdown'] = [
            {'name': 'Entries', 'bytes': entries_size},
            {'name': 'Dialog', 'bytes': dialog_size},
            {'name': 'AppLog', 'bytes': applog_size},
            {'name': 'Versions', 'bytes': versions_size},
            {'name': 'Other', 'bytes': max(0, other_size)},
        ]

        # Top 5 tables by activity
        cur.execute("""
            SELECT relname, seq_scan, idx_scan,
                   n_tup_ins, n_tup_upd, n_tup_del, n_live_tup
            FROM pg_stat_user_tables
            ORDER BY (n_tup_ins + n_tup_upd + n_tup_del) DESC
            LIMIT 5
        """)
        metrics['top_tables'] = [
            {
                'name': r[0], 'seq_scan': r[1], 'idx_scan': r[2],
                'inserts': r[3], 'updates': r[4], 'deletes': r[5],
                'live_rows': r[6],
            }
            for r in cur.fetchall()
        ]

    return metrics


def collect_processes():
    """Scan /proc for key processes."""
    # Two Apache instances: ePIC's (apache2@epic, run with -d /etc/apache2-epic) and the personal one, every other
    # apache2 process (ops/ec2dev/caddy/README.md § The two Apache instances).
    counts = {
        'apache2': 0,
        'apache2-epic': 0,
        'cloudwatch-agent': 0,
        'action_agent': 0,
        'supervisord': 0,
    }

    for pid_dir in os.listdir('/proc'):
        if not pid_dir.isdigit():
            continue
        try:
            with open(f'/proc/{pid_dir}/cmdline', 'rb') as f:
                cmdline = f.read().decode('utf-8', errors='replace').replace('\x00', ' ')
            if '/etc/apache2-epic' in cmdline:
                counts['apache2-epic'] += 1
            elif 'apache2' in cmdline:
                counts['apache2'] += 1
            if 'amazon-cloudwatch-agent' in cmdline:
                counts['cloudwatch-agent'] += 1
            if 'action_agent' in cmdline:
                counts['action_agent'] += 1
            if 'supervisord' in cmdline:
                counts['supervisord'] += 1
        except (PermissionError, FileNotFoundError):
            continue

    return counts


def collect_cloudwatch():
    """Fetch 24h CloudWatch metrics via boto3."""
    try:
        import boto3
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        cw = boto3.client('cloudwatch', region_name='us-east-1')
        # Keep CloudWatch calls cheap: daily bins only. Use completed Eastern
        # calendar days, so each point represents midnight-to-midnight ET
        # rather than a partial current-day bucket.
        tz_et = ZoneInfo('America/New_York')
        today_et = datetime.now(tz_et).date()
        start = datetime(2026, 2, 1, tzinfo=tz_et).astimezone(timezone.utc)
        end = datetime(
            today_et.year, today_et.month, today_et.day, tzinfo=tz_et
        ).astimezone(timezone.utc)

        def day_point(d):
            ts = d['Timestamp'].astimezone(tz_et)
            return {
                'date': ts.strftime('%Y-%m-%d'),
                'hour': ts.strftime('%m/%d'),  # legacy key consumed by UI
                'avg': round(d['Average'], 1),
            }

        metrics = {}
        metrics['daily_period'] = 'Eastern complete days'
        metrics['daily_start'] = start.astimezone(tz_et).date().isoformat()
        metrics['daily_end_exclusive'] = end.astimezone(tz_et).date().isoformat()

        # CPU Utilization from AWS/EC2
        resp = cw.get_metric_statistics(
            Namespace='AWS/EC2',
            MetricName='CPUUtilization',
            Dimensions=[{'Name': 'InstanceId', 'Value': INSTANCE_ID}],
            StartTime=start,
            EndTime=end,
            Period=86400,
            Statistics=['Average'],
        )
        cpu_points = sorted(resp['Datapoints'], key=lambda d: d['Timestamp'])
        metrics['cpu_daily'] = [day_point(d) for d in cpu_points]
        metrics['cpu_hourly'] = metrics['cpu_daily']  # backward-compatible UI key
        if cpu_points:
            metrics['cpu_latest_daily_avg'] = metrics['cpu_daily'][-1]['avg']
            metrics['cpu_avg_24h'] = metrics['cpu_latest_daily_avg']

        # CWAgent metrics — uses host dimension (not InstanceId)
        # disk_used_percent has extra dimensions (path, device, fstype)
        _CWAGENT_DIMS = {
            'disk_used_percent': [
                {'Name': 'host', 'Value': CWAGENT_HOST},
                {'Name': 'path', 'Value': '/'},
                {'Name': 'device', 'Value': 'nvme0n1p1'},
                {'Name': 'fstype', 'Value': 'ext4'},
            ],
        }
        _DEFAULT_DIMS = [{'Name': 'host', 'Value': CWAGENT_HOST}]
        for metric_name in ['mem_used_percent', 'swap_used_percent', 'disk_used_percent']:
            try:
                resp = cw.get_metric_statistics(
                    Namespace='CWAgent',
                    MetricName=metric_name,
                    Dimensions=_CWAGENT_DIMS.get(metric_name, _DEFAULT_DIMS),
                    StartTime=start,
                    EndTime=end,
                    Period=86400,
                    Statistics=['Average'],
                )
                points = sorted(resp['Datapoints'], key=lambda d: d['Timestamp'])
                if points:
                    daily_key = f'{metric_name}_daily'
                    metrics[daily_key] = [day_point(d) for d in points]
                    metrics[f'{metric_name}_hourly'] = metrics[daily_key]
                else:
                    logger.warning("CWAgent %s: no datapoints returned", metric_name)
            except Exception as e:
                logger.error("CWAgent %s failed: %s", metric_name, e)

        return metrics
    except Exception as e:
        return {'error': str(e)}


def _pid_alive(pid_str):
    """Check if a PID is alive by probing /proc."""
    try:
        return os.path.exists(f'/proc/{int(pid_str)}')
    except (ValueError, TypeError):
        return False


def _find_proc(search_term):
    """Find a process PID by scanning /proc cmdlines.

    Avoids reliance on /tmp PID files which are invisible under
    Apache's PrivateTmp=yes namespace.
    """
    for pid_dir in os.listdir('/proc'):
        if not pid_dir.isdigit():
            continue
        try:
            with open(f'/proc/{pid_dir}/cmdline', 'rb') as f:
                cmdline = f.read().decode('utf-8', errors='replace')
            if search_term in cmdline:
                return pid_dir
        except (PermissionError, FileNotFoundError):
            continue
    return None


def _collect_agents(now):
    """Check health of tjai agent processes."""
    agents = []

    # Action agent — PID + heartbeat + uptime + restart flag from sysconfig
    pid = SysConfig.objects.filter(key='action_agent_pid').values_list('value', flat=True).first()
    hb = SysConfig.objects.filter(key='action_agent_heartbeat').values_list('value', flat=True).first()
    started = SysConfig.objects.filter(key='action_agent_started').values_list('value', flat=True).first()
    restart_pending = bool(SysConfig.objects.filter(key='action_agent_restart_requested').exclude(value='').first())
    alive = _pid_alive(pid) if pid else False
    hb_min = round((now - float(hb)) / 60, 1) if hb else None
    uptime_min = round((now - float(started)) / 60, 1) if started else None
    agents.append({
        'name': 'Action Agent',
        'pid': pid,
        'alive': alive,
        'heartbeat_min': hb_min,
        'uptime_min': uptime_min,
        'restart_pending': restart_pending,
        'status': 'running' if alive and hb_min is not None and hb_min < 10 else 'stale' if alive else 'down',
    })

    # Wrangler agent — PID + pulse from sysconfig (docs/wrangler.md). The pulse
    # comes from a loop that never executes work, so 'stale' here means a
    # stopped or wedged process, never a long-running action.
    w_pid = SysConfig.objects.filter(key='wrangler_pid').values_list('value', flat=True).first()
    w_hb = SysConfig.objects.filter(key='wrangler_heartbeat').values_list('value', flat=True).first()
    w_started = SysConfig.objects.filter(key='wrangler_started').values_list('value', flat=True).first()
    w_inflight = SysConfig.objects.filter(key='wrangler_inflight').values_list('value', flat=True).first()
    if w_pid or w_hb:
        w_alive = _pid_alive(w_pid) if w_pid else False
        w_hb_min = round((now - float(w_hb)) / 60, 1) if w_hb else None
        w_uptime_min = round((now - float(w_started)) / 60, 1) if w_started else None
        agents.append({
            'name': 'Wrangler',
            'pid': w_pid,
            'alive': w_alive,
            'heartbeat_min': w_hb_min,
            'uptime_min': w_uptime_min,
            'inflight': int(w_inflight) if w_inflight else 0,
            'restart_pending': False,
            'status': 'running' if w_alive and w_hb_min is not None and w_hb_min < 10
                      else 'stale' if w_alive else 'down',
        })

    # AI agents — status, health, errors from sysconfig
    for agent_name, agent_id in [('Research Agent', 'research-agent'),
                                  ('Picks Agent', 'picks-agent')]:
        a_status = SysConfig.objects.filter(
            key=f'agent_{agent_id}_status'
        ).values_list('value', flat=True).first() or 'idle'
        a_launched = SysConfig.objects.filter(
            key=f'agent_{agent_id}_launched'
        ).values_list('value', flat=True).first()
        a_completed = SysConfig.objects.filter(
            key=f'agent_{agent_id}_completed'
        ).values_list('value', flat=True).first()
        a_health = SysConfig.objects.filter(
            key=f'agent_{agent_id}_health'
        ).values_list('value', flat=True).first()
        a_last_activity = SysConfig.objects.filter(
            key=f'agent_{agent_id}_last_activity'
        ).values_list('value', flat=True).first()
        a_error = SysConfig.objects.filter(
            key=f'agent_{agent_id}_last_error'
        ).values_list('value', flat=True).first()
        a_error_time = SysConfig.objects.filter(
            key=f'agent_{agent_id}_last_error_time'
        ).values_list('value', flat=True).first()

        detail = {}
        if a_status == 'running' and a_launched:
            detail['running_min'] = round((now - float(a_launched)) / 60, 1)
        if a_completed:
            detail['completed_min'] = round((now - float(a_completed)) / 60, 1)
        if a_health:
            detail['health'] = a_health
        if a_last_activity:
            detail['last_activity_min'] = round((now - float(a_last_activity)) / 60, 1)
        if a_error:
            detail['last_error'] = a_error
        if a_error_time:
            detail['last_error_min'] = round((now - float(a_error_time)) / 60, 1)

        agents.append({
            'name': agent_name,
            'status': a_status,
            **detail,
        })

    # Telegram bot and Supervisord — scan /proc instead of /tmp PID files
    # (Apache's PrivateTmp=yes makes /tmp PID files invisible to subprocesses)
    for name, search_term in [('Telegram Bot', 'tg_bot'), ('Supervisord', 'supervisord')]:
        found_pid = _find_proc(search_term)
        agents.append({
            'name': name,
            'pid': found_pid,
            'alive': found_pid is not None,
            'status': 'running' if found_pid else 'down',
        })

    return agents


# The Etaverse asset store's files, mirrored nightly to Dropbox (etaverse/scripts/backup_assets.py),
# which writes each run's outcome here.
ETAVERSE_ASSET_BACKUP_STATUS = Path.home() / 'etaverse-asset-backup' / 'status.json'


def collect_etaverse_asset_backup():
    """The last run of the Etaverse asset backup: when, whether it succeeded, how much it holds."""
    try:
        status = json.loads(ETAVERSE_ASSET_BACKUP_STATUS.read_text())
    except FileNotFoundError:
        return {'exists': False}
    except (OSError, ValueError) as e:
        logger.error("Cannot read %s: %s", ETAVERSE_ASSET_BACKUP_STATUS, e)
        return {'exists': True, 'ok': False, 'message': f'status unreadable: {e}'}
    finished = status.get('finished') or 0
    return {
        'exists': True,
        'ok': bool(status.get('ok')),
        'age_hours': round((time.time() - finished) / 3600, 1) if finished else None,
        'files': status.get('files'),
        'gb': round((status.get('bytes') or 0) / 1e9, 1),
        'destination': status.get('destination'),
        'message': status.get('message') or '',
    }


def collect_backups():
    """Check tjai backup health."""
    backup_root = Path.home() / 'tjai-backups' / 'server'
    result = {
        'path': str(backup_root),
        'exists': backup_root.exists(),
        'total_days': 0,
        'latest': None,
        'recent': [],
    }

    if not backup_root.exists():
        return result

    # Find all date directories (YYYY-MM-DD pattern)
    day_dirs = sorted(
        [d for d in backup_root.iterdir() if d.is_dir() and len(d.name) == 10],
        reverse=True,
    )
    result['total_days'] = len(day_dirs)

    if not day_dirs:
        return result

    # Last 30 days of backups
    for day_dir in day_dirs[:30]:
        day_info = {'date': day_dir.name}
        gz_path = day_dir / 'tjai-db.sql.gz'
        if gz_path.exists():
            gz_size = gz_path.stat().st_size
            day_info['gz_mb'] = round(gz_size / (1024 * 1024), 1)
            # Get uncompressed size from gzip trailer (last 4 bytes = size mod 2^32)
            try:
                with open(gz_path, 'rb') as f:
                    f.seek(-4, 2)
                    raw_size = int.from_bytes(f.read(4), 'little')
                    # gzip trailer stores size mod 2^32; for files > 4GB this wraps
                    day_info['raw_mb'] = round(raw_size / (1024 * 1024), 1)
            except Exception:
                day_info['raw_mb'] = None
            # Check other expected files
            expected = ['env-www.env', 'env-home.env', 'env-corun.env',
                        'env-swf-remote.env', 'env-etaverse.env',
                        'env-primus.env', 'env-pax-eden.env',
                        'etaverse.conf']
            missing = [f for f in expected if not (day_dir / f).exists()]
            day_info['files_ok'] = not missing
            day_info['missing_files'] = missing
            data_dir = day_dir / 'data'
            day_info['data_files'] = sum(1 for _ in data_dir.rglob('*') if _.is_file()) if data_dir.is_dir() else 0
        else:
            day_info['gz_mb'] = None
            day_info['raw_mb'] = None
            day_info['files_ok'] = False
            day_info['missing_files'] = ['tjai-db.sql.gz']
            day_info['data_files'] = 0
        result['recent'].append(day_info)

    # Keep 'latest' for backward compat with health assessment
    latest_dir = day_dirs[0]
    expected_files = ['tjai-db.sql.gz', 'corun-db.sql.gz', 'swf-remote-db.sql.gz',
                      'etaverse-db.sql.gz', 'primus-db.sql.gz',
                      'pax-eden-db.sql.gz', 'env-www.env', 'env-home.env',
                      'env-corun.env', 'env-swf-remote.env', 'env-etaverse.env',
                      'env-primus.env', 'env-pax-eden.env', 'etaverse.conf']
    found = {}
    for name in expected_files:
        p = latest_dir / name
        found[name] = p.stat().st_size if p.exists() else None

    data_dir = latest_dir / 'data'
    data_file_count = sum(1 for f in data_dir.rglob('*') if f.is_file()) if data_dir.is_dir() else 0

    db_size = found.get('tjai-db.sql.gz')
    result['etaverse_assets'] = collect_etaverse_asset_backup()
    result['latest'] = {
        'date': latest_dir.name,
        'files': found,
        'data_files': data_file_count,
        'db_size_mb': round(db_size / (1024 * 1024), 1) if db_size else None,
        'all_present': all(v is not None for v in found.values()) and data_file_count > 0,
    }

    return result



def collect_web_apps():
    """Check epic-devcloud web apps are responding."""
    import urllib.request
    apps = {
        '/prod/': 'https://epic-devcloud.org/prod/',
        '/doc/': 'https://epic-devcloud.org/doc/',
    }
    results = {}
    for label, url in apps.items():
        try:
            req = urllib.request.Request(url, method='GET')
            with urllib.request.urlopen(req, timeout=10) as resp:
                results[label] = {
                    'status': resp.status,
                    'ok': 200 <= resp.status < 400,
                }
        except Exception as e:
            results[label] = {
                'status': safe_truncate(str(e), 80),
                'ok': False,
            }
    caddyfile = Path('/etc/caddy/Caddyfile')
    try:
        caddy_text = caddyfile.read_text()
        skip_verify_count = caddy_text.count('tls_insecure_skip_verify')
        loopback_https = 'reverse_proxy https://127.0.0.1:8443' in caddy_text
        protected = loopback_https and skip_verify_count >= 3
        results['/ingress/'] = {
            'status': 'loopback TLS isolated' if protected else 'loopback TLS cert validation risk',
            'ok': protected,
        }
    except Exception as e:
        logger.error("Caddy ingress guard failed: %s", e, exc_info=True)
        results['/ingress/'] = {
            'status': safe_truncate(f'Caddy guard failed: {e}', 80),
            'ok': False,
        }
    return results


def collect_tjai():
    """Collect tjai application stats."""
    now = time.time()
    metrics = {}

    # Entry counts by kind
    kind_counts = dict(
        Entry.objects.filter(deleted_at__isnull=True)
        .values_list('kind').annotate(c=Count('id'))
    )
    metrics['entries_by_kind'] = kind_counts
    metrics['entries_active'] = sum(kind_counts.values())
    metrics['entries_deleted'] = Entry.objects.filter(deleted_at__isnull=False).count()
    metrics['entries_total'] = metrics['entries_active'] + metrics['entries_deleted']

    # Contexts and tags
    metrics['contexts'] = Context.objects.count()
    metrics['unique_tags'] = TagStats.objects.count()

    # Recent activity
    metrics['modified_24h'] = Entry.objects.filter(
        deleted_at__isnull=True, timestamp_modified__gte=now - 86400
    ).count()
    metrics['modified_1h'] = Entry.objects.filter(
        deleted_at__isnull=True, timestamp_modified__gte=now - 3600
    ).count()

    # Machines
    machines = []
    for m in Machine.objects.filter(is_active=1):
        name = m.hostname or m.machine_id[:8]
        age_min = int((now - m.last_sync) / 60) if m.last_sync else None
        machines.append({'name': name, 'last_sync_min': age_min})
    machines.sort(key=lambda x: x['name'])
    metrics['machines'] = machines

    # Agents
    metrics['agents'] = _collect_agents(now)

    # Action entries
    actions = list(Entry.objects.filter(
        kind='action', deleted_at__isnull=True
    ).exclude(status='done'))
    # Bulk-fetch agent sysconfig keys
    agent_sysconfig = {}
    for sc in SysConfig.objects.filter(key__startswith='agent_'):
        agent_sysconfig[sc.key] = sc.value
    metrics['actions'] = []
    for a in actions:
        data = a.data or {}
        last_run = data.get('last_run')
        action_id = data.get('entry_id')
        action_info = {
            'id': str(a.id),
            'entry_id': action_id,
            'content': safe_truncate(a.content, 60),
            'trigger': data.get('trigger', '?'),
            'interval_h': data.get('interval_hours', 24),
            'last_run_min': round((now - last_run) / 60, 1) if last_run else None,
        }
        scheduled_time = data.get('scheduled_time')
        if scheduled_time:
            action_info['scheduled_time'] = scheduled_time
        if action_id:
            agent_status = agent_sysconfig.get(f'agent_{action_id}_status')
            launched = agent_sysconfig.get(f'agent_{action_id}_launched')
            completed = agent_sysconfig.get(f'agent_{action_id}_completed')
            tracking = agent_sysconfig.get(f'agent_{action_id}_tracking')
            action_info['agent_status'] = agent_status
            if launched:
                action_info['agent_launched_min'] = round(
                    (now - float(launched)) / 60, 1)
            if completed:
                action_info['agent_completed_min'] = round(
                    (now - float(completed)) / 60, 1)
            last_activity = agent_sysconfig.get(f'agent_{action_id}_last_activity')
            if launched and (last_activity or completed):
                try:
                    end = float(last_activity) if last_activity else float(completed)
                    action_info['agent_duration_min'] = round(
                        (end - float(launched)) / 60, 1)
                except (ValueError, TypeError) as e:
                    logger.warning("Agent %s duration calc failed: %s", action_id, e)
            if tracking:
                action_info['agent_tracking'] = tracking
        metrics['actions'].append(action_info)

    # Log entries count
    metrics['log_entries'] = AppLog.objects.count()

    return metrics


def assess_health(system, postgres, tjai=None, backups=None, web_apps=None, **_kwargs):
    """Determine health status from metrics.

    Returns the status and the issues as (level, message) pairs; the level is
    what lets a caller name the causes of the status it just reached.
    """
    issues = []
    cpu_count = system.get('cpu_count', 1)
    load = system.get('load_5m', 0)  # 5m avg — less noisy than 1m
    mem_avail = system.get('mem_available_pct', 100)
    disk = system.get('disk_used_pct', 0)
    swap = system.get('swap_used_pct', 0)
    cache_hit = postgres.get('cache_hit_ratio', 100)

    # RED thresholds
    if load > 3 * cpu_count:
        issues.append(('red', f'Load {load} > 3x CPUs ({cpu_count})'))
    if mem_avail < 10:
        issues.append(('red', f'Memory available {mem_avail}% < 10%'))
    if disk > 90:
        issues.append(('red', f'Disk {disk}% > 90%'))
    # cache_hit is the shared_buffers ratio over the last ~24h of samples
    # (windowed_cache_hit), not the lifetime cumulative ratio — cumulative
    # counters recover from a cold-read burst only by dilution, which held
    # the banner red for days. It still understates true cache effectiveness
    # (reads served from the OS page cache count as misses), so thresholds
    # stay low. Do not raise to 99%.
    if cache_hit < 90:
        issues.append(('red', f'PG cache hit {cache_hit}% < 90%'))
    if swap > 50:
        issues.append(('red', f'Swap {swap}% > 50%'))

    # YELLOW thresholds (skip if already red for same metric)
    red_prefixes = {i[1].split()[0] for i in issues}
    if 'Load' not in red_prefixes and load > 2 * cpu_count:
        issues.append(('yellow', f'Load {load} > 2x CPUs ({cpu_count})'))
    if 'Memory' not in red_prefixes and mem_avail < 20:
        issues.append(('yellow', f'Memory available {mem_avail}% < 20%'))
    if 'Disk' not in red_prefixes and disk > 80:
        issues.append(('yellow', f'Disk {disk}% > 80%'))
    if 'PG' not in red_prefixes and cache_hit < 95:
        issues.append(('yellow', f'PG cache hit {cache_hit}% < 95%'))
    if 'Swap' not in red_prefixes and swap > 20:
        issues.append(('yellow', f'Swap {swap}% > 20%'))

    # Agent health
    if tjai:
        for agent in tjai.get('agents', []):
            name = agent.get('name', '?')
            st = agent.get('status', 'down')
            if st == 'down':
                issues.append(('red', f'{name} is down'))
            elif st == 'stale':
                issues.append(('yellow', f'{name} heartbeat stale'))

    # Backup health
    if backups:
        latest = backups.get('latest')
        if not backups.get('exists') or not latest:
            issues.append(('red', 'No backups found'))
        else:
            from datetime import datetime, timedelta
            try:
                latest_date = datetime.strptime(latest['date'], '%Y-%m-%d').date()
                age_days = (datetime.now().date() - latest_date).days
                if age_days > 2:
                    issues.append(('red', f'Latest backup is {age_days} days old'))
                elif age_days > 1:
                    issues.append(('yellow', f'Latest backup is {age_days} days old'))
            except ValueError as e:
                logger.error("Cannot parse backup date %r: %s", latest['date'], e)
                issues.append(('yellow', f'Cannot parse backup date: {latest["date"]}'))
            if not latest.get('all_present'):
                missing = [k for k, v in latest.get('files', {}).items() if v is None]
                if missing:
                    issues.append(('yellow', f'Backup missing: {", ".join(missing)}'))
            assets = backups.get('etaverse_assets') or {}
            if not assets.get('exists'):
                issues.append(('yellow', 'Etaverse asset backup has not run'))
            elif not assets.get('ok'):
                issues.append(('red', f"Etaverse asset backup failed: {assets.get('message') or 'no reason given'}"))
            elif assets.get('age_hours') is not None and assets['age_hours'] > 36:
                issues.append(('yellow', f"Etaverse asset backup is {assets['age_hours']:.0f} hours old"))
            db_mb = latest.get('db_size_mb')
            if db_mb is not None and db_mb < 1:
                issues.append(('red', f'Backup DB dump too small ({db_mb} MB)'))

    # Web app health
    if web_apps:
        for label, info in web_apps.items():
            if not info.get('ok'):
                issues.append(('red', f'{label} down: {info.get("status", "?")}'))

    if any(level == 'red' for level, _ in issues):
        status = 'red'
    elif any(level == 'yellow' for level, _ in issues):
        status = 'yellow'
    else:
        status = 'green'

    return status, issues


# A red item reaches the live LLM sessions on this host as one peer message: when it turns red, then again every
# 24 hours while it stays red. Yellow sends nothing, and clearing sends nothing (docs/server.md § System Health
# Monitoring). The sender is this script's own registration, kept offline so it is never listed as a peer.
LLM_ALARMS_KEY = 'system_health_llm_alarms'
LLM_ALARM_REPEAT_SECONDS = 24 * 3600
LLM_ALARM_SENDER = ('tjai-system-health', 'tjai health')


def _alarm_item(message):
    """A red item's identity across runs: its text less its numbers, so "3 days old" and "4 days old" are one item."""
    return re.sub(r'\d+(?:\.\d+)?', '#', message)


def _host_name():
    """This machine's location name (~/.tjai/config.json), which names its sessions' host group."""
    return json.loads((Path.home() / '.tjai' / 'config.json').read_text())['location_name']


def message_red_items(issues, now):
    """Send the red items due a message to the host's live sessions, and keep when each was last sent."""
    red = {_alarm_item(msg): msg for level, msg in issues if level == 'red'}
    stored = SysConfig.objects.filter(key=LLM_ALARMS_KEY).values_list('value', flat=True).first()
    try:
        sent = json.loads(stored) if stored else {}
    except ValueError as e:
        logger.error("Unreadable %s, starting afresh: %s", LLM_ALARMS_KEY, e)
        sent = {}
    # An item that cleared is forgotten, so its next turn to red is said at once.
    sent = {item: at for item, at in sent.items() if item in red}
    due = {item: msg for item, msg in red.items() if now - sent.get(item, 0) >= LLM_ALARM_REPEAT_SECONDS}
    if due:
        try:
            from tjai_app import comms
            host = _host_name()
            sender = comms.register_session(LLM_ALARM_SENDER[0], LLM_ALARM_SENDER[1], host, 'script', state='offline')
            comms.send_message(sender['id'], f"System health red on {host}: {'; '.join(due.values())}. "
                               "https://etaverse.com/tjai/system/ (said again every 24 h while it stays red)",
                               str(uuid.uuid4()), resource=f'host:{host}')
            sent.update({item: now for item in due})
        except ValueError as e:
            # No live session on the host: nothing is marked sent, so the next run tries again.
            logger.info("Red items not messaged: %s", e)
        except Exception as e:
            logger.error("Red items not messaged: %s", e)
    SysConfig.objects.update_or_create(key=LLM_ALARMS_KEY, defaults={'value': json.dumps(sent), 'timestamp_modified': now})


def transition_reason(status, issues):
    """The causes that put the system in `status`, for a transition notice title."""
    return '; '.join(msg for level, msg in issues if level == status)


def main():
    system = collect_system()
    postgres = collect_postgres()
    processes = collect_processes()
    cloudwatch = collect_cloudwatch()
    backups = collect_backups()
    tjai = collect_tjai()
    web_apps = collect_web_apps()

    status, issues = assess_health(system, postgres, tjai, backups, web_apps=web_apps)
    issue_msgs = [msg for _, msg in issues]

    health_data = {
        'timestamp': time.time(),
        'status': status,
        'issues': issue_msgs,
        'recheck': False,
        'system': system,
        'postgres': postgres,
        'processes': processes,
        'cloudwatch': cloudwatch,
        'backups': backups,
        'tjai': tjai,
        'web_apps': web_apps,
    }

    previous_status = SysConfig.objects.filter(
        key='system_health_status',
    ).values_list('value', flat=True).first()
    now = time.time()
    SysConfig.objects.update_or_create(
        key='system_health_status',
        defaults={'value': status, 'timestamp_modified': now},
    )
    SysConfig.objects.update_or_create(
        key='system_health_data',
        defaults={'value': json.dumps(health_data), 'timestamp_modified': now},
    )

    if previous_status in ('green', 'yellow', 'red') and previous_status != status:
        title = f'System state {previous_status} → {status}'
        reason = transition_reason(status, issues)
        if reason:
            title = f'{title} — {reason}'
        try:
            from tjai_app import capcom
            capcom.emit_tjai_notice(
                source=capcom.TJAI_SYSTEM_SOURCE,
                title=title,
                url='/tjai/system/',
                severity={'green': 'info', 'yellow': 'warning', 'red': 'alarm'}[status],
                detail=('\n'.join(issue_msgs) if issue_msgs
                        else 'All monitored systems normal.'),
            )
        except Exception as e:
            logger.error("System transition Capcom notice failed: %s", e)

    message_red_items(issues, now)

    if issue_msgs:
        logger.info("Health: %s (%s)", status.upper(), '; '.join(issue_msgs))
    else:
        logger.debug("Health: %s", status.upper())


if __name__ == '__main__':
    main()
