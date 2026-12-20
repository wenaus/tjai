"""Check the personal Scroll adapter against a private temporary PostgreSQL database."""
import os
from datetime import timedelta
from pathlib import Path
import subprocess
import tempfile
import uuid


def check():
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connections
    from django.test import Client
    from django.contrib.auth import get_user_model
    from tjai_app import dialog
    from tjai_app.comms_models import LLMSession
    from django.utils import timezone

    with connections['default'].cursor() as cursor:
        cursor.execute('SHOW unix_socket_directories')
        assert cursor.fetchone()[0] == os.environ['PGHOST']
    # 0013 already creates the GIN index that 0014 adds to the model state.
    call_command('migrate', 'tjai_app', '0013', interactive=False, verbosity=0)
    call_command('migrate', 'tjai_app', '0014', fake=True, interactive=False, verbosity=0)
    call_command('migrate', interactive=False, verbosity=0)
    call_command('makemigrations', 'tjai_app', check=True, dry_run=True, verbosity=0)
    client = Client()
    assert client.get('/scroll/feed').status_code == 302
    client.force_login(get_user_model().objects.create_user('reader'))
    response = client.get('/scroll/')
    html = response.content
    assert b'id="top-menu"' in html and b'aria-current="page">Scroll' in html
    assert b'/tjai/static/tjai/menu.css' in html
    nonce = response['Content-Security-Policy'].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">'.encode() in html
    assert b'/tjai/scroll/feed' in html and b'/tjai/scroll/assets/scroll.js' in html
    assert client.get('/scroll/assets/scroll.js').status_code == 200

    for i in range(3):
        LLMSession.objects.create(id=str(uuid.uuid4()), native_id=str(i), host='test',
            client='claude' if i == 1 else 'codex', resources=['session:agent'] if i == 2 else [],
            name='analysis' if i < 2 else 'ops', last_seen=timezone.now())
    labels = {51: dict(model='example-a', reasoning_effort='high'),
              52: dict(model='example-b', reasoning_effort='xhigh'),
              54: dict(model='example-c')}
    start = timezone.now() - timedelta(hours=24, minutes=20)
    for i in range(100):
        dialog.record_dialog(dict(hostname='test', client='claude-code' if i % 3 == 1 else 'codex',
            session_id=str(i % 3),
            role='assistant', phase='commentary' if i == 51 else 'final', content=f'Example {i}',
            source_id=str(i), timestamp=(start + timedelta(minutes=i//2)).isoformat(), **labels.get(i, {})))

    dialog.record_dialog(dict(hostname='test', client='codex', session_id='0',
        role='assistant', content_type='thinking', content='Excluded record', source_id='100'))

    def feed(**fields):
        r = client.get('/scroll/feed', fields)
        assert r.status_code == 200, r.content
        return r.json()

    for role, text in [('user', '## Memory Writing Agent: Phase 2 (Consolidation)'), ('assistant', 'AUTOMATEDJOB')]:
        dialog.record_dialog(dict(hostname='test', client='codex', session_id='background',
            role=role, content=text, source_id=role, timestamp=timezone.now().isoformat()))
    assert not feed(q='AUTOMATEDJOB')['turns']
    recent = feed(session='analysis')
    assert set(recent['sessions']) == {'analysis', 'ops', '_myboard', '_tcboard'}
    assert recent['sessions']['ops']['kind'] == 'agent' and 'kind' not in recent['sessions']['analysis']
    assert recent['before'] and len(recent['turns']) == 60
    head = recent['turns'][0]['id']
    older = feed(session='analysis', before=head)
    all_rows = older['turns'] + recent['turns']
    assert len({r['id'] for r in all_rows}) == len(all_rows) == 67
    assert all(r['session'] == 'analysis' for r in all_rows)
    assert {r['speaker'] for r in all_rows} == {
        'Claude', 'Codex', 'example-a · high', 'example-b · xhigh', 'example-c'}
    latest = recent['turns'][-1]['time']
    assert older['sessions']['analysis']['latest'] == latest
    assert feed(q='Example 51')['sessions']['analysis']['latest'] == latest
    assert feed(after=recent['turns'][-1]['id'])['sessions']['ops']['latest'] == latest
    assert not feed(q='Excluded')['turns']
    assert not feed(q='Example 12')['turns']
    assert len(feed(q='Example 12', days=2)['turns']) == 1
    assert len(feed(q='Example 12', days=0)['turns']) == 1
    assert client.get('/scroll/feed', {'q':'Example', 'days':'1.5'}).status_code == 400
    hit, = feed(q='Example 51')['turns']
    assert hit['phase'] == 'commentary'
    assert hit in feed(turn=hit['id'])['turns']
    assert client.get('/scroll/feed', {'turn':hit['id'], 'session':'ops'}).status_code == 400
    assert not feed(after=feed()['turns'][-1]['id'])['turns']

    from tjai_app.teamcomms_dialog import project_message
    from tjai_app.teamcomms_transcript import project_event
    from tjai_app.dialog_context import DIALOG_TAG, CURRENT_DIALOG_CONTEXT
    from tjai_app.models import Entry, Tag

    source = 'https://test.invalid'
    owner, author = str(uuid.uuid4()), str(uuid.uuid4())
    agent = dict(participant_id=author, participant_name='Remote', participant_kind='ai')
    recipient = dict(participant_id=owner, participant_name='Reader', participant_kind='human')
    message = dict(message_id=str(uuid.uuid4()), author_id=author, content='Calibration news',
                   topic='Tracking', created_at=timezone.now().isoformat(),
                   audience={}, publication_snapshot={}, viewer_relation={'received': True})
    # A local capture of the same message must not produce a second result.
    echo = Entry.objects.create(id=str(uuid.uuid4()), context_id=CURRENT_DIALOG_CONTEXT,
        content='Calibration news', kind='memory', timestamp_created=latest, timestamp_modified=latest,
        data=dict(role='peer', peer_source='teamcomms', message_id=message['message_id'], session_id='0'))
    Tag.objects.create(entry=echo, tag_name=DIALOG_TAG)
    assert project_message(source, message, agent, [recipient])
    assert not project_message(source, message, agent, [recipient])
    event = dict(event_id=1, role='assistant', content='Shared transcript', content_length=17,
                 participant_id=author, attribution=dict(recorder_id=author, participant_id=author),
                 native_id='0', session_id=str(uuid.uuid4()), source_id='1', source_sequence=1,
                 host='remote', client='codex', phase='final', occurred_at=timezone.now().isoformat())
    assert project_event(source, event, {author:agent}, owner)
    tc = feed(session='_teamcomms')
    assert tc['sessions']['_teamcomms']['name'] == 'TeamComms'
    msg, shared = tc['turns']
    assert msg['topic'] == 'Tracking' and 'Reader' in msg['audience'] and msg['ai_peer']
    assert shared['source'] == 'Shared dialog'
    assert [r['session'] for r in tc['turns']] == ['_teamcomms'] * 2
    assert feed(session='_teamcomms', q='Calibration')['turns'] == [msg]
    assert feed(session='_teamcomms', after=msg['id'])['turns'] == [shared]
    assert feed(session='_teamcomms', turn=msg['id'])['turns'] == [msg, shared]
    assert client.get('/scroll/feed', {'turn':hit['id'], 'session':'_teamcomms'}).status_code == 400
    mixed = feed(session=['analysis', '_teamcomms'])['turns']
    assert mixed[-2:] == [msg, shared] and len({r['id'] for r in mixed}) == len(mixed)
    assert feed(q='Calibration')['turns'] == [msg]
    assert tc['sessions']['_teamcomms']['people'] == [
        dict(name='Remote', via_ai=True, latest=shared['time'], turn=shared['id'])]
    # Ignore automatic greetings for paging, recency and authorship. Do not count
    # passive recipients or people whose only turn falls outside the week.
    def publish(who, text, days=0):
        record = dict(message, author_id=who['participant_id'], message_id=str(uuid.uuid4()),
                      content=text, created_at=(timezone.now()-timedelta(days=days)).isoformat())
        assert project_message(source, record, who, [])
    publish(dict(recipient, participant_id=str(uuid.uuid4()), participant_name='Earlier'), 'Old turn', 8)
    publish(recipient, 'Hi, can we run the calibration?', 2)
    publish(dict(agent, participant_id=str(uuid.uuid4()), operator_id=owner, operator_name='Reader'),
            'AI Hi — how should we record greetings?', 1)
    publish(agent, 'AI Hi — remote (claude, model) on host. Working on: greetings. '
                   'Coordinating through TeamComms; no reply needed.')
    recent_tc = feed(session='_teamcomms')
    assert len(recent_tc['turns']) == 5 and recent_tc['turns'][-1] == shared
    assert recent_tc['sessions']['_teamcomms']['latest'] == shared['time']
    assert not feed(session='_teamcomms', after=shared['id'])['turns']
    people = feed(session='_teamcomms', q='Calibration')['sessions']['_teamcomms']['people']
    assert [p['name'] for p in people] == ['Remote', 'Reader'] and people[1]['via_ai']
    assert people == feed(q='absent')['sessions']['_teamcomms']['people']
    assert people == feed(session='ops')['sessions']['_teamcomms']['people']
    from tjai_app.scroll_boards import project, TC_URL
    from tjai_app.dialog_people import SYNC_KEY
    from tjai_app.models import SysConfig
    import json
    import time
    from tjai_app.models import Entry
    assert b'name="scroll-board"' in html and b'data-csrf=""' not in html
    def save(**fields):
        return client.post('/scroll/board', fields, content_type='application/json')
    note = save(text='Notebook **bravo**', origin=head).json()['id']
    assert not Entry.objects.get(pk=note).name
    assert next(r for r in feed(session='analysis', turn=head)['turns'] if r['id'] == head)['boardLinks'] == [{'id':note, 'board':'_myboard'}]
    mine = feed(session='_myboard')['turns'][0]
    def read(turn):
        return client.post('/scroll/seen', {turn['id']:turn['unread']}, content_type='application/json')
    assert mine['unread'] and feed(session='ops')['sessions']['_myboard']['unread'] == 1
    assert read(mine).status_code == 200
    assert 'unread' not in feed(session='_myboard')['turns'][0]
    assert mine['origin'] == head and mine['text'] == 'Notebook **bravo**'
    assert feed(q='bravo', days=0)['turns'][0]['id'] == note
    assert not feed(q='bravo', session='analysis')['turns']
    assert [r['id'] for r in feed(session=['analysis', '_myboard'])['turns']][-1] == note
    assert save(id=note, revision=mine['revision'], text='Edited bravo').status_code == 200
    assert save(id=note, revision=mine['revision'], text='Stale').status_code == 409
    assert save(text='Independent note').status_code == 200
    older_note, newer_note = feed(session='_myboard')['turns']
    assert read(newer_note).status_code == 200 and read(mine).status_code == 200
    assert feed(session='_myboard')['sessions']['_myboard']['unread'] == 1
    assert read(older_note).status_code == 200
    assert 'unread' not in feed(session='_myboard')['sessions']['_myboard']
    record = dict(entry_id=str(uuid.uuid4()), revision=1, created_at=timezone.now().isoformat(),
                  state=dict(tags=['scroll-board'], status='active', content='Shared item'))
    ref = save(teamDraft=True, origin=head, text='Shared item').json()['reference']
    record['state']['content'] += '\n\n<!-- scroll-ref:' + ref + ' -->'
    projected = project(TC_URL, record, 'Jane')
    tc_note = feed(session='_tcboard')['turns'][0]
    assert tc_note['boardUrl'] == TC_URL + '/entries/' + record['entry_id'] + '?board=tc'
    assert not tc_note['canDelete']
    access = {'id':owner, 'role':'admin', 'at':time.time()}
    SysConfig.objects.create(key=SYNC_KEY, value=json.dumps(
        {'local_person_id':owner, 'board_access':access}), timestamp_modified=time.time())
    assert not feed(session='_tcboard')['turns'][0]['canDelete']
    get_user_model().objects.filter(username='reader').update(is_superuser=True)
    assert feed(session='_tcboard')['turns'][0]['canDelete']
    assert tc_note['origin'] == head and tc_note['text'] == 'Shared item'
    assert {'id':projected, 'board':'_tcboard'} in next(r for r in feed(session='analysis', turn=head)['turns'] if r['id'] == head)['boardLinks']
    assert feed(session='_tcboard')['turns'][0]['speaker'] == 'Jane'
    edited = dict(record, revision=2, modified_at=(timezone.now()+timedelta(seconds=1)).isoformat(),
                  state=dict(record['state'], content='Edited in TC'))
    assert project(TC_URL, edited, 'Jane') == projected
    mixed = feed(session=['analysis', '_tcboard'], turn=projected)['turns']
    assert mixed[-1]['text'] == 'Edited in TC' and len(mixed) == 31
    assert feed(session=['analysis', '_tcboard'], before=projected)['turns'][-1]['session'] == 'analysis'
    assert save(id=projected, text='Wrong destination').status_code == 404
    assert mine['canDelete']
    stats = feed(session='_myboard')['sessions']['_myboard']
    assert stats['count'] == 2 and stats['lastEntry'] == newer_note['time']
    to_delete = dict(id=note, revision=older_note['revision'], action='delete')
    assert save(**to_delete).status_code == 400
    assert save(id=note, revision=mine['revision'], action='delete', confirmed=True).status_code == 409
    assert save(**to_delete, confirmed=True).json()['deleted']
    original = next(r for r in feed(session='analysis', turn=head)['turns'] if r['id'] == head)
    assert original['boardLinks'] == [{'id':projected, 'board':'_tcboard'}]
    client.force_login(get_user_model().objects.create_user('other'))
    assert save(id=newer_note['id'], revision=newer_note['revision'], action='delete', confirmed=True).status_code == 404
    assert not feed(session='_myboard')['turns'] and not feed(q='bravo', days=0)['turns']
    assert not feed(session='_tcboard')['turns'][0]['origin']
    assert not feed(session='_tcboard')['turns'][0]['canDelete']
    assert 'boardLinks' not in next(r for r in feed(session='analysis', turn=head)['turns'] if r['id'] == head)
    assert save(id=note, text='Other operator').status_code == 404
    connections.close_all()
    print('PASS migrations, login, mounted assets, grouped sessions, timestamp ties, search and context')


if __name__ == '__main__':
    bindir = Path(subprocess.check_output(['pg_config', '--bindir'], text=True).strip())
    with tempfile.TemporaryDirectory(prefix='tjai-scroll-') as tmp:
        root = Path(tmp)
        data = root / 'db'
        os.environ.update(DJANGO_DATABASE_URL='postgresql:///postgres',
            PGHOST=tmp, DJANGO_SETTINGS_MODULE='tjai_project.settings.base',
            DJANGO_ALLOWED_HOSTS='testserver', DJANGO_FORCE_SCRIPT_NAME='/tjai')
        subprocess.run([bindir/'initdb', '-D', data, '--auth=trust', '--no-locale', '-E', 'UTF8'],
                       check=True, stdout=subprocess.DEVNULL)
        ctl = [bindir/'pg_ctl', '-D', data, '-w']
        subprocess.run([*ctl, '-l', root/'postgres.log', '-o', f"-k {tmp} -c listen_addresses=''", 'start'],
                       check=True, stdout=subprocess.DEVNULL)
        try:
            check()
        finally:
            subprocess.run([*ctl, '-m', 'fast', 'stop'], check=True, stdout=subprocess.DEVNULL)
