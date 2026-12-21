#!/usr/bin/env python3
"""Import authorized sent/received TeamComms history into the personal dialog view.

Uses the existing connector's authenticated read command. No message publication,
session enrollment, receipt mutation or native transcript edit occurs.
"""

import argparse
from datetime import datetime
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import time

import bootstrap  # noqa: F401

from django.db import transaction

from tjai_app.dialog_people import SYNC_KEY, sync_state
from tjai_app.models import SysConfig
from tjai_app.teamcomms_dialog import person, project_message, refresh_exchange_people
from tjai_app.teamcomms_transcript import directory_identities, project_event


def save_state(state):
    SysConfig.objects.update_or_create(key=SYNC_KEY, defaults={
        'value': json.dumps(state), 'timestamp_modified': time.time(),
    })


def call(args, tool, query):
    result = subprocess.run([
        args.connector_python, '-m', 'teamcomms.connectors.cli',
        '--config', str(args.config), 'call', tool, json.dumps(query),
    ], capture_output=True, text=True, timeout=45)
    if result.returncode:
        # The connector handles credential loading. Do not persist its process
        # environment, request headers or arbitrary response bodies in TJAI.
        print(result.stderr, file=sys.stderr)
        raise RuntimeError(f'TeamComms {tool} read failed (exit {result.returncode})')
    page = json.loads(result.stdout)
    if page.get('error'):
        raise ValueError(f'TeamComms {tool} returned an error')
    return page


def read_page(args, cursor):
    query = {'direction': 'all', 'limit': 100}
    if cursor:
        query['cursor'] = cursor
    page = call(args, 'get_message_history', query)
    if page.get('schema_version') != 1:
        raise ValueError('TeamComms history returned an error or unsupported schema')
    if (not isinstance(page.get('messages'), list) or len(page['messages']) > 100
            or not isinstance(page.get('has_more'), bool)):
        raise ValueError('TeamComms history has an invalid page shape')
    if not isinstance(page.get('next_cursor'), str) or not page['next_cursor']:
        raise ValueError('TeamComms history did not return a continuation cursor')
    if page['messages'] and cursor == page['next_cursor']:
        raise ValueError('TeamComms history cursor did not advance')
    return page


def read_identities(args, *, viewer=None):
    rows, offset = [], 0
    while True:
        page = call(args, 'list_participants', {'limit': 200, 'offset': offset})
        rows.extend(page['participants'])
        following = page['next_offset']
        if following is None:
            identities = directory_identities(rows)
            if viewer is not None:
                for row in rows:
                    if (row.get('active') and row['kind'] == 'human'
                            and row['participant_id'] == viewer['local_person_id']):
                        viewer['board_access'] = {'id': row['participant_id'], 'role': row['role'], 'at': time.time()}
                        break
                else:
                    viewer.pop('board_access', None)
                save_state(viewer)
            return identities
        if type(following) is not int or following <= offset:
            raise ValueError('TeamComms directory cursor did not advance')
        offset = following


def sync_transcripts(args, source, state):
    """Walk newest-to-oldest to a committed event ID, retaining partial walks.

    Occurrence times cannot be a cursor: an explicitly shared older turn can
    be published later. Broker event IDs are serialized at publication.
    """
    cursor = state.get('transcript_cursor', 0)
    before = state.get('transcript_before')
    head = state.get('transcript_pending_head') or cursor
    identities = None
    added = 0
    for _ in range(args.max_pages):
        query = {'limit': 100, 'max_chars': 30000}
        if before:
            query['before_id'] = before
        page = call(args, 'get_dialog', query)
        events = page['events']
        ids = [event['event_id'] for event in events]
        if (any(type(value) is not int or value <= 0 for value in ids)
                or ids != sorted(set(ids), reverse=True)
                or (before and ids and ids[0] >= before)):
            raise ValueError('TeamComms transcript event order is invalid')
        if ids:
            head = max(head, ids[0])
        new = [event for event in events if event['event_id'] > cursor]
        if new and identities is None:
            identities = read_identities(args)
        complete = not page['next_before_id'] or len(new) < len(events)
        with transaction.atomic():
            for event in new:
                if event['role'] not in {'human', 'assistant'}:
                    continue
                if event['truncated']:
                    full = call(args, 'get_dialog', {
                        'event_id': event['event_id'], 'limit': 1, 'max_chars': 16000})
                    if len(full['events']) != 1 or full['events'][0]['event_id'] != event['event_id']:
                        raise ValueError('TeamComms transcript full-content read changed identity')
                    event = full['events'][0]
                added += project_event(source, event, identities, state['local_person_id'])
            before = page['next_before_id']
            if not complete and (type(before) is not int or not ids or before != ids[-1]):
                raise ValueError('TeamComms transcript continuation is invalid')
            state = {**state, 'transcript_cursor': head if complete else cursor,
                     'transcript_before': None if complete else before,
                     'transcript_pending_head': None if complete else head,
                     'transcript_last_success': time.time(),
                     'transcript_complete': complete,
                     'transcript_coverage': page['coverage']}
            save_state(state)
        if complete:
            break
    return added, state


def sync_comments(args, known, identities):
    """Team comments are separate notes referencing a fixed board revision."""
    from tjai_app.models import BoardComment
    from tjai_app.scroll_boards import COMMENT_TAG, TAG
    parents = dict(known.values_list('data__tc_entry', 'pk'))
    cached = BoardComment.objects.filter(tc_revision__isnull=False, removed=False)
    revisions = {str(pk): n for pk, n in cached.values_list('pk', 'tc_revision')}
    offset, seen = 0, set()
    while True:
        page = call(args, 'search_entries', {'tag': COMMENT_TAG, 'status': 'active', 'limit': 100, 'offset': offset})
        for summary in page['entries']:
            key = summary['entry_id']
            if summary['revision'] == revisions.get(key):
                seen.add(key)
                continue
            record = call(args, 'get_entry', {'entry_id': key, 'max_content_length': 40000})
            state = record['state']
            refs = [r for r in state['relations'] if r['relation'] == 'comment' and r['revision']]
            if (len(refs) != 1 or refs[0]['entry_id'] not in parents or TAG in state['tags'] or
                    COMMENT_TAG not in state['tags'] or state['status'] != 'active' or
                    record.get('next_content_offset') is not None):
                continue
            author = record['author_id']
            BoardComment.objects.update_or_create(pk=key, defaults=dict(
                entry_id=parents[refs[0]['entry_id']], version=refs[0]['revision'],
                content=state['content'], author_id=author, removed=False,
                author=identities.get(author, {}).get('participant_name', 'TeamComms'),
                timestamp=datetime.fromisoformat(record['created_at']), tc_revision=record['revision']))
            seen.add(key)
        following = page['next_offset']
        if following is None:
            break
        if following <= offset:
            raise ValueError('Team comment cursor did not advance')
        offset = following
    cached.filter(pk__in=revisions.keys() - seen).update(removed=True)


def sync_board(args, source, state):
    """Read tagged team entries with the same identity as the dialog import."""
    from tjai_app.models import Entry
    from tjai_app.scroll_boards import TAG, TC, TC_URL, board_filter, project
    if source != TC_URL:
        return
    known = Entry.objects.filter(board_filter([TC], None))
    revisions = dict(known.filter(data__has_key='item_labels').values_list('data__tc_entry', 'data__tc_revision'))
    seen, offset, identities = set(), 0, None
    while True:
        page = call(args, 'search_entries', {'tag': TAG, 'status': 'active', 'limit': 100, 'offset': offset})
        if identities is None and page['entries']:
            identities = read_identities(args, viewer=state)
        for summary in page['entries']:
            key = summary['entry_id']
            seen.add(key)
            if summary['revision'] == revisions.get(key):
                continue
            record = call(args, 'get_entry', {'entry_id': key, 'max_content_length': 40000})
            author = identities.get(record['author_id'], {}).get('participant_name', 'TeamComms')
            if record['revision'] == summary['revision']:
                project(source, dict(record, modified_at=summary['modified_at']), author)
        following = page['next_offset']
        if following is None:
            break
        if following <= offset:
            raise ValueError('Team board cursor did not advance')
        offset = following
    # Drop archived or untagged copies from Scroll only after a complete read.
    retired = set(known.values_list('data__tc_entry', flat=True)) - seen
    if retired:
        known.filter(data__tc_entry__in=list(retired)).update(deleted_at=time.time())

    if seen:
        sync_comments(args, known, identities)

    # A minute can contain several edits. Fill gaps newest first and cap the
    # extra connector calls so catch-up does not monopolize the importer.
    from django.db.models import Count
    from tjai_app.models import TeamBoardRevision
    from tjai_app.scroll_boards import cache_revision
    budget = 6
    for pk, key, latest, count in known.annotate(n=Count('teamboardrevision')).values_list(
            'pk', 'data__tc_entry', 'data__tc_revision', 'n'):
        if count >= latest or key not in seen:
            continue
        numbers = set(TeamBoardRevision.objects.filter(entry_id=pk).values_list('number', flat=True))
        for number in range(latest, 0, -1):
            if number in numbers:
                continue
            record = call(args, 'get_entry', {'entry_id': key, 'revision': number, 'max_content_length': 40000})
            if record['entry_id'] != key or record['revision'] != number:
                raise ValueError('Team board revision changed identity')
            author = identities.get(record['author_id'], {}).get('participant_name', 'TeamComms')
            cache_revision(pk, record, author)
            budget -= 1
            if not budget:
                return


def session_presence(args, owner):
    """One directory snapshot for weekly presence and live message targets."""
    people, offset = {}, 0
    cutoff = time.time() - 7 * 86400
    while True:
        page = call(args, 'list_sessions', {
            'offset': offset, 'limit': 100, 'include_offline': True})
        for session in page['sessions']:
            kind = session['participant_kind']
            if kind not in ('human', 'ai') or (kind == 'ai' and not session.get('operator_id')):
                continue
            # A dormant receiver can keep sending heartbeats indefinitely.
            stamp = session['last_active_at'] if session.get('dormant') else session['last_seen']
            seen = datetime.fromisoformat(stamp).timestamp()
            if seen < cutoff and not session['online']:
                continue
            key, name = person(session)
            row = people.setdefault(key, dict(id=key, name=name, sessions=set(), latest=0))
            row['latest'] = max(row['latest'], seen)
            if session['online']:
                row['sessions'].add(session['session_id'])
        following = page['next_offset']
        if following is None:
            break
        if type(following) is not int or following <= offset:
            raise ValueError('Invalid TeamComms session cursor')
        offset = following
    weekly = [dict(id=r['id'], name=r['name'], count=len(r['sessions']), latest=r['latest'])
              for r in sorted(people.values(), key=lambda p: (p['name'].casefold(), p['id']))]
    targets = [dict(id=r['id'], name=r['name'], count=r['count'])
               for r in weekly if r['count'] and r['id'] != owner]
    return dict(weekly_people=weekly, online_people=targets, presence_at=time.time())


def sync(args):
    source = json.loads(args.config.read_text())['url'].rstrip('/')
    state = sync_state()
    if state.get('source') and state['source'] != source:
        raise ValueError('TeamComms dialog is already bound to another source')
    added = 0
    for _ in range(args.max_pages):
        page = read_page(args, state.get('cursor'))
        viewer = page['viewer']
        owner_id, _ = person(viewer)
        if (state.get('viewer_participant_id')
                and state['viewer_participant_id'] != viewer['participant_id']):
            raise ValueError('TeamComms dialog credential changed participant identity')
        with transaction.atomic():
            page_added = 0
            for message in page['messages']:
                relation = message['viewer_relation']
                if not (relation['sent'] or relation['received']):
                    raise ValueError('TeamComms history contains an unrelated message')
                page_added += project_message(source, message, message['author_identity'],
                    [recipient['identity'] for recipient in message['recipients']],
                    message.get('sender_session'), local_person_id=owner_id)
            added += page_added
            # An exchange's people change only with a new message (project_message refuses a changed one), and
            # the refresh reads every projected message, so a page that adds none keeps the last count.
            if page_added or state.get('messages') is None:
                total = refresh_exchange_people()
            else:
                total = state['messages']
            state = {**state, 'source': source, 'cursor': page['next_cursor'],
                     'viewer_participant_id': viewer['participant_id'],
                     'local_person_id': owner_id, 'last_success': time.time(),
                     'complete': not page['has_more'], 'messages': total, 'error': None}
            save_state(state)
        if not page['has_more']:
            break
    try:
        directory = session_presence(args, state['local_person_id'])
    except Exception as exc:
        print('TeamComms session directory unavailable:', type(exc).__name__, file=sys.stderr)
        directory = dict(online_people=None, presence_at=0)
    state = {**state, **directory}
    save_state(state)
    transcript_added, state = sync_transcripts(args, source, state)
    try:
        sync_board(args, source, state)
    except Exception as exc:
        print('Team board refresh failed:', type(exc).__name__, file=sys.stderr)
    print(json.dumps({'added': added, 'messages': state['messages'], 'complete': state['complete'],
                      'transcript_added': transcript_added,
                      'transcript_complete': state['transcript_complete']}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path,
                        default=Path.home() / '.config/teamcomms/torre-ai/connector.json')
    parser.add_argument('--connector-python', default=str(Path.home() / 'teamcomms-venv/bin/python'))
    parser.add_argument('--max-pages', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.max_pages <= 1000:
        parser.error('--max-pages must be between 1 and 1000')
    lock = Path.home() / '.cache/tjai/teamcomms-dialog.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('TeamComms dialog sync already running')
            return
        try:
            sync(args)
        except Exception as exc:
            state = sync_state()
            save_state({**state, 'error': type(exc).__name__, 'last_error': time.time()})
            raise


if __name__ == '__main__':
    main()
