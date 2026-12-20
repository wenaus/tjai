"""Run with PYTHONPATH=. .venv/bin/python scripts/test_poke_comments.py. No live data."""
import time
import uuid
from types import SimpleNamespace

import django
from django.conf import settings

urlpatterns = []
settings.configure(
    ROOT_URLCONF=__name__,
    SECRET_KEY='test', INSTALLED_APPS=['django.contrib.auth', 'django.contrib.contenttypes', 'tjai_app'],
    DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}},
    TEMPLATES=[{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'APP_DIRS': True}],
    ALLOWED_HOSTS=['testserver'], TIME_ZONE='America/New_York',
)
django.setup()

from django.db import connection
from django.test import RequestFactory
from tjai_app import poke, poke_views
from tjai_app.models import Context, Entry, EntryVersion, SysConfig, Tag

with connection.schema_editor() as editor:
    for model in (Context, Entry, EntryVersion, Tag, SysConfig):
        editor.create_model(model)
# Versioning takes a PostgreSQL lock. This test has a single writer.
connection.connection.create_function('hashtextextended', 2, lambda *_: 1)
connection.connection.create_function('pg_advisory_xact_lock', 1, lambda _: None)
factory = RequestFactory()


def page(entry, **fields):
    path = f'/poke/{entry.id}/?embed=1'
    request = factory.post(path, {'modified_ts': entry.timestamp_modified, **fields}) if fields else factory.get(path)
    request.user = SimpleNamespace(username='tester', is_authenticated=True)
    return poke_views.poke_page(request, entry.id)


for state, category in [('open', 'attention'), ('open', 'keep'), ('approved', 'attention'),
                        ('deferred', 'attention')]:
    now = time.time()
    info = dict(state=state, category=category, owner='test', answer='Prior response')
    if state == 'approved':
        info['decision_ref'] = 'web'
    if state == 'deferred':
        info.update(defer_until=now+86400, defer_date='tomorrow')
    entry = Entry.objects.create(id=str(uuid.uuid4()), kind='memory', status='active',
        timestamp_created=now, timestamp_modified=now, content='Example\n\nTest only.',
        data={'entry_id': f'poke-{state}-{category}', 'poke': info})
    # The first submit button is the implicit submitter when pressing Return.
    html = page(entry).content.decode()
    assert 'value="comment"' in html.split('<button', 1)[1].split('>', 1)[0]
    assert page(entry, action='approve', answer='Old tab').status_code == 409
    assert page(entry, action='comment', response='   ').status_code == 409
    assert page(entry, action='comment', response='A < B').status_code == 302
    assert page(entry, action='comment', response='Stale').status_code == 409
    entry.refresh_from_db()
    saved = poke.poke_action(entry.id, 'comment', entry.timestamp_modified, answer='Second')
    assert [c['text'] for c in saved['comments']] == ['A < B', 'Second']
    assert [c['source'] for c in saved['comments']] == ['poke:web:tester', 'poke:mcp']
    entry.refresh_from_db()
    assert {k: v for k, v in entry.data['poke'].items() if k != 'comments'} == info
    assert 'A &lt; B' in page(entry).content.decode()
    if state != 'approved':
        assert page(entry, action='approve', response='Explicit approval').status_code == 302
        approved = poke.get_pokes(entry.id)
        assert approved['state'] == 'approved' and approved['comments'] == saved['comments']
    print('PASS', state, category)
