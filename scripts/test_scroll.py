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
            client='claude' if i == 1 else 'codex',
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

    recent = feed(session='analysis')
    assert set(recent['sessions']) == {'analysis', 'ops'}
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
