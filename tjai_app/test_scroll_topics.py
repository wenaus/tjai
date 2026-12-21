"""Focused integration check for the personal topic index, with synthetic dialog."""
import time
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from django.utils import timezone

from .comms_models import LLMSession
from .dialog_artifacts import catalogue, register
from .dialog_context import CURRENT_DIALOG_CONTEXT, DIALOG_TAG
from .models import Context, DialogTopic, Entry, Tag
from .scroll_topics import change


class TopicTest(TestCase):
    def setUp(self):
        now = time.time()
        context, _ = Context.objects.get_or_create(name=CURRENT_DIALOG_CONTEXT, defaults={
            'timestamp_created': now, 'timestamp_modified': now})
        self.ids = []
        for i in range(65):
            stamp = now - (65-i)*65
            text = 'Lunar Relay telemetry'
            if i == 0:
                text += ' [Reference](https://example.org/guide)'
            if i == 64:
                text += ' signal beacon antenna'
            row = Entry.objects.create(id=str(uuid4()), context=context, content=text,
                kind='memory', timestamp_created=stamp, timestamp_modified=stamp,
                data={'session_id': 'left' if i < 40 else 'right', 'role': 'assistant' if i % 2 else 'user', 'client': 'test'})
            Tag.objects.create(entry=row, tag_name=DIALOG_TAG)
            self.ids.append(row.pk)
        self.owner = get_user_model().objects.create_superuser('reader')
        self.client.force_login(self.owner)

    def test_board_choices_use_scroll_assignments(self):
        from .models import DialogAssociation, DialogTurnTag

        turn = self.ids[0]
        Tag.objects.create(entry_id=turn, tag_name='unrelated')
        root = DialogTopic.objects.create(name='Science', changed=1)
        child = DialogTopic.objects.create(name='Telemetry', parent=root, changed=1)
        DialogTopic.objects.create(name='Unused', changed=1)
        DialogAssociation.objects.create(topic=child, turn=turn, stamp=1, accepted=True)
        DialogTurnTag.objects.create(turn=turn, tag='Design', accepted=True)
        DialogTurnTag.objects.create(turn=turn, tag='Status', accepted=False)
        url = reverse('scroll_board')
        saved = self.client.post(url, dict(text='Note', labels=dict(topic='Run', tags=['Label', 'design'])),
                                 content_type='application/json')
        self.assertEqual(saved.status_code, 200)
        for board in ('_myboard', '_tcboard'):
            choices = self.client.post(url, dict(action='label_choices', board=board),
                                       content_type='application/json').json()
            self.assertCountEqual(choices['topics'], ['Science', 'Telemetry', 'Run'])
            self.assertEqual(choices['parents'], {'Telemetry': 'Science'})
            self.assertEqual(choices['tags'], ['Design', 'Label'])

    def test_prompt_binding(self):
        session = LLMSession.objects.create(id=str(uuid4()), host='testhost', native_id='right',
            client='test', name='fixture', last_seen=timezone.now())
        row = Entry.objects.get(pk=self.ids[-1])
        row.data['hostname'] = session.host
        row.save(update_fields=['data'])
        item = dict(url='https://example.org/guide', title='Telemetry handbook', topics=['Telemetry'])
        saved = register([item], session.pk, create_topics=True)
        self.assertEqual(saved['saved'][0]['turn'], row.pk)
        peer = Entry.objects.get(pk=self.ids[-2])
        peer.data.update(hostname=session.host, role='peer')
        peer.timestamp_created = row.timestamp_created + 5
        peer.save(update_fields=['data', 'timestamp_created'])
        with self.assertRaisesRegex(ValueError, 'peer message'):
            register([item], session.pk)

    def test_delayed_completion(self):
        import json
        feed = reverse('scroll_feed')
        rows = self.client.get(feed, {'hours': 24}).json()['turns']
        known = {r['id']:r['modified'] for r in rows}
        stamp = rows[4]['time'] + 1
        row = Entry.objects.create(id=str(uuid4()), kind='memory', context_id=CURRENT_DIALOG_CONTEXT,
            content='Completed all measurements', timestamp_created=stamp, timestamp_modified=time.time(),
            data=dict(role='assistant', session_id='left', client='test', phase='final'))
        Tag.objects.create(entry=row, tag_name=DIALOG_TAG)
        Entry.objects.filter(pk=rows[1]['id']).update(content='revised', timestamp_modified=time.time())
        earlier = self.ids[0]
        Entry.objects.filter(pk=earlier).update(timestamp_modified=time.time())
        poll = self.client.post(feed, dict(hours=24, low=rows[0]['time'], high=rows[-1]['time'], opened=time.time()-1,
            visible=json.dumps(known))).json()
        self.assertEqual([r['id'] for r in poll['turns']], [rows[1]['id'], row.pk])
        self.assertEqual(poll['sync']['drop'], [])
        self.assertIn(earlier, [t[0] for t in poll['sync']['earlier']])
        self.assertEqual(poll['turns'][1]['time'], stamp)

    def test_range_count(self):
        feed = reverse('scroll_feed')
        past = time.time() - 5 * 86400
        Entry.objects.filter(pk__in=self.ids[:3]).update(timestamp_created=past)
        for days, total in [(3, 62), (7, 65)]:
            query = dict(start=int(time.time()) - days * 86400, until=int(time.time()), hours=24)
            first = self.client.get(feed, query).json()
            self.assertEqual(first['total'], total)
            self.assertEqual(len(first['turns']), 60)
            rest = self.client.get(feed, dict(query, before=first['turns'][0]['id'])).json()
            self.assertEqual(len(rest['turns']), total - 60)

    def test_tag_counts(self):
        from .scroll_tags import set_tag
        feed = reverse('scroll_feed')
        for i in [0, 2, 64]:
            set_tag(self.ids[i], 'Design', True)
        set_tag(self.ids[64], 'Decision', True)
        set_tag(self.ids[3], 'Status', False, reader=True)
        a = change(dict(action='create', name='Engineering'))
        b = change(dict(action='create', name='Optics'))
        ref = dict(url='https://example.org/chart', title='Optical test chart',
                   topics=[a,b], turn_id=self.ids[0])
        register([ref, dict(ref, url='https://example.org/test')])

        def view(**params):
            return self.client.get(feed, {'hours': 24, **params}).json()

        all_tags = [dict(tag='Design', count=3), dict(tag='Artifact', count=1),
                    dict(tag='Decision', count=1)]
        page = view()
        self.assertEqual(len(page['turns']), 60)
        self.assertEqual(page['tagCounts'], all_tags)
        self.assertEqual(view(before=page['turns'][0]['id'])['tagCounts'], all_tags)
        filtered = view(tag='Decision')
        self.assertEqual(filtered['tagCounts'], all_tags)
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(view(session='left', tag='Design')['tagCounts'],
                         [dict(tag='Design', count=2), dict(tag='Artifact', count=1)])
        self.assertEqual(view(topic=a)['tagCounts'], [dict(tag='Artifact', count=1), dict(tag='Design', count=1)])
        self.assertEqual(view(q='beacon')['tagCounts'], view(session='right')['tagCounts'])
        self.assertEqual(view(q='nonexistent')['tagCounts'], [])
        self.assertEqual(view(hours=1)['tagCounts'], [dict(tag='Decision', count=1), dict(tag='Design', count=1)])
        self.client.force_login(get_user_model().objects.create_user('guest'))
        self.assertNotIn('tagCounts', view())

    def test_dialog_tags(self):
        from .scroll_tags import set_tag
        from .dialog_intervals import curate
        status = 'Work continued.\n\nStatus at 16:25 local time:\n\n' + 'The calibration is complete. ' * 4
        Entry.objects.filter(pk__in=[self.ids[35], self.ids[55]]).update(content=status)
        topic = change(dict(action='create', name='Receiver'))
        curate('Calibrate station', [topic], self.ids[32], self.ids[39])
        register([dict(url='https://example.org/out', title='Test chart', topics=[topic], turn_id=self.ids[34])])
        feed = reverse('scroll_feed')
        self.assertFalse(self.client.get(feed, {'tag':'Status'}).json()['turns'])
        for i in (35, 55):
            set_tag(self.ids[i], 'Status', True)
        def hits(tag, **scope):
            return self.client.get(feed, dict(tag=tag, **scope)).json()['turns']
        self.assertEqual(len(hits('Status')), 2)
        self.assertEqual([t['id'] for t in hits('Status', session='left', hours=24, topic=topic,
                         interval=self.ids[32])], [self.ids[35]])
        self.assertFalse(hits('Status', session='right', topic=topic, hours=24))
        self.assertEqual(hits('Artifact', topic=topic)[0]['id'], self.ids[34])
        self.assertFalse(hits('Artifact', session='right'))
        set_tag(self.ids[35], 'Handoff', True, notes='Review the test chart.')
        turn = hits('Handoff')[0]
        self.assertEqual(turn['handoff'], 'Review the test chart.')
        self.assertEqual(turn['tags'], ['Status', 'Handoff'])
        interval = self.client.get(feed, dict(hours=24, topic=topic, interval=self.ids[32], tag='Status')).json()
        self.assertEqual(interval['tagCounts'], [dict(tag=name, count=1) for name in ['Artifact','Handoff','Status']])
        result = self.client.post(reverse('scroll_topics'), dict(action='tag', turn=self.ids[35],
                                  tag='Status', enabled=False), content_type='application/json')
        self.assertEqual(result.status_code, 200)
        self.assertFalse(hits('Status', session='left'))
        with self.assertRaises(ValueError):
            set_tag(self.ids[35], 'Status', True)
        self.client.force_login(get_user_model().objects.create_user('guest'))
        self.assertEqual(self.client.get(feed, {'tag':'Handoff'}).status_code, 400)
        self.assertFalse(any('handoff' in t or 'tags' in t for t in self.client.get(feed).json()['turns']))

    def test_browser_reports(self):
        from .dialog_intervals import curate
        feed = reverse('scroll_feed')
        report = '::browser-complete{title="Checked {example}"}'
        Entry.objects.filter(pk=self.ids[35]).update(content=report)
        Entry.objects.filter(pk=self.ids[37]).update(content=report + '\nActual reply')
        Entry.objects.filter(pk=self.ids[38]).update(content=report)  # User quoting the directive.
        Entry.objects.filter(pk=self.ids[39]).update(content='  ' + report + '\n' + report)
        query = dict(session='left', hours=24)
        data = self.client.get(feed, query).json()
        self.assertEqual(data['sessions']['left']['latest'], Entry.objects.get(pk=self.ids[38]).timestamp_created)
        self.assertEqual(len(data['turns']), 38)
        self.assertEqual(data['turns'][-1]['text'], report)
        self.assertEqual(data['turns'][-2]['text'], 'Actual reply')
        self.assertNotIn('browser-complete', data['turns'][-2]['html'])
        poll = self.client.get(feed, dict(query, after=self.ids[38])).json()
        self.assertEqual(poll['turns'], [])
        key = change(dict(action='create', name='Measurements'))
        curate('Receiver setup', [key], self.ids[32], self.ids[38])
        topic = self.client.get(feed, dict(query, topic=key)).json()
        self.assertEqual([t['id'] for t in topic['turns']], self.ids[32:35] + self.ids[36:39])
        self.assertEqual(topic['turns'][-2]['text'], 'Actual reply')
        self.assertEqual(Entry.objects.get(pk=self.ids[35]).content, report)

    def test_background_session_refresh(self):
        feed = reverse('scroll_feed')
        self.assertIn('right', self.client.get(feed).json()['sessionChoices'])
        start = Entry.objects.get(pk=self.ids[40])
        start.data.update(role='harness', client='codex')
        start.content = '## Memory Writing Agent: Phase 2'
        start.save(update_fields=['data', 'content'])
        # The same worker handles the next poll inside the same minute.
        fresh = self.client.get(feed).json()
        self.assertNotIn('right', fresh['sessionChoices'])
        self.assertFalse(any(t['session'] == 'right' for t in fresh['turns']))
        alone = Entry.objects.get(pk=self.ids[35])
        alone.data.update(role='harness', session_id='only-system')
        alone.save(update_fields=['data'])
        self.assertNotIn('only-system', self.client.get(feed).json()['sessionChoices'])

    def test_live_sessions_outside_activity_sample(self):
        from .comms import register_session
        from .scroll import _sessions
        from .scroll_tags import set_tag
        self.addCleanup(_sessions.cache_clear)
        feed = reverse('scroll_feed')
        now = time.time()

        def view(**filters):
            return self.client.get(feed, dict(hours=24, **filters)).json()

        # More than 240 real turns have arrived since either operator last spoke.
        rows = [Entry(id=str(uuid4()), kind='memory', context_id=CURRENT_DIALOG_CONTEXT,
                      content='Recent exchange', timestamp_created=now-i/10, timestamp_modified=now,
                      data=dict(role='assistant', session_id='busy', client='test')) for i in range(245)]
        Entry.objects.bulk_create(rows)
        Tag.objects.bulk_create([Tag(entry=row, tag_name=DIALOG_TAG) for row in rows])
        self.assertEqual(view()['sessionChoices'], ['busy', 'left', 'right'])
        for i, name in enumerate(['active-one', 'idle-one', 'new-one', 'background']):
            native = str(uuid4())
            register_session(native, name, 'desktop', 'codex', delivery='codex_app_server',
                             state='active' if i == 0 else 'idle')
            if i == 2:
                continue
            row = Entry.objects.get(pk=self.ids[i])
            row.data.update(session_id=native, hostname='desktop', client='codex')
            if i == 3:
                row.data['role'] = 'harness'
                row.content = '## Memory Writing Agent: Phase 2'
            row.save()
        data = view()
        self.assertEqual(data['sessionChoices'], ['active-one', 'busy', 'idle-one', 'left', 'new-one', 'right'])
        self.assertNotIn('latest', data['sessions']['new-one'])
        self.assertEqual(data['sessions']['idle-one']['latest'], Entry.objects.get(pk=self.ids[1]).timestamp_created)
        self.assertEqual(len(data['promptTargets']), 3)
        self.assertEqual(view(q='beacon')['sessionChoices'], ['right'])
        set_tag(self.ids[0], 'Design', True)
        self.assertEqual(view(tag='Design')['sessionChoices'], ['active-one'])
        self.assertEqual(view(start=int(now)-30, until=int(now)+1)['sessionChoices'], ['busy'])

    def test_topic_move_and_delete(self):
        from .dialog_intervals import curate
        from .dialog_curation import new_subject
        from .dialog_artifacts import resolve
        from .models import DialogInterval
        url = reverse('scroll_topics')
        def post(**args):
            return self.client.post(url, args, content_type='application/json')

        root = change(dict(action='create', name='Observatory'))
        key = change(dict(action='create', name='Mirror alignment'))
        curate('Align the second mirror', [key], self.ids[0], self.ids[5])
        register([dict(url='https://example.org/data', title='Alignment plate', topics=[key], turn_id=self.ids[2])])
        move = dict(action='parent', id=key, parent=root, expected_parent=None)
        self.assertEqual(post(**move).status_code, 200)
        self.assertEqual(post(**move).status_code, 400)
        self.assertEqual(post(action='parent', id=key, parent=None, expected_parent=root).status_code, 200)
        self.assertEqual(post(**move).status_code, 200)
        self.assertEqual(post(action='discard', id=root, confirmed=True, expected_parent=None).status_code, 400)
        self.assertEqual(post(action='discard', id=key, expected_parent=root).status_code, 400)
        self.assertEqual(post(action='discard', id=key, confirmed=True, expected_parent=None).status_code, 400)
        self.assertEqual(post(action='discard', id=key, confirmed=True, expected_parent=root).json(), {'id':root})
        self.assertEqual(DialogInterval.objects.get().links.filter(topic_id=root).count(), 6)
        self.assertEqual(len(catalogue(root)['artifacts']), 1)
        self.assertEqual(new_subject('Mirror alignment'), int(root))
        self.assertEqual(resolve('MIRROR   Alignment', True).pk, int(root))
        with self.assertRaises(ValueError):
            change(dict(action='create', name='mirror alignment'))
        self.assertEqual(post(action='discard', id=root, confirmed=True, expected_parent=None).status_code, 200)
        for former in ('Observatory', 'Mirror Alignment'):
            with self.assertRaises(ValueError):
                resolve(former, True)
            with self.assertRaises(ValueError):
                new_subject(former)
        self.assertEqual(Entry.objects.filter(pk__in=self.ids).count(), 65)

    def test_refile(self):
        from .dialog_intervals import curate
        from .models import DialogInterval
        from .scroll_topics import refile, visible
        source = change(dict(action='create', name='Receiver'))
        target = change(dict(action='create', name='Observatory'))
        curate('Select the location', [source], self.ids[0], self.ids[5])
        interval = DialogInterval.objects.get()
        saved = register([dict(url='https://example.org/map', title='Site map', topics=[source], turn_id=self.ids[0])])
        change(dict(action='assign', id=target, turn=self.ids[0]))
        refile(source, target, intervals=[interval.pk], products=[saved['saved'][0]['id']])
        self.assertEqual(visible().filter(topic_id=target).count(), 6)
        self.assertFalse(visible().filter(topic_id=source).exists())
        self.assertEqual(len(catalogue(target)['artifacts']), 1)

    def test_timeline_artifacts(self):
        feed = reverse('scroll_feed')
        key = change(dict(action='create', name='Measurements'))
        other = change(dict(action='create', name='Plans'))
        ref = dict(url='https://example.org/guide', title='Relay design', topics=[key, other],
                   turn_id=self.ids[0])
        register([ref, dict(ref, url='https://example.org/other', turn_id=self.ids[-1])])
        def markers(**params):
            query = dict(hours=24, session='left', **params)
            return self.client.get(feed, query).json()['topics']['timeline']['artifacts']
        self.assertEqual([r['title'] for r in markers()], [ref['title']])
        self.assertEqual(markers()[0]['topics'], ['Measurements', 'Plans'])
        self.assertEqual(markers()[0]['session'], 'test')
        self.assertEqual(markers(until=int(Entry.objects.get(pk=self.ids[0]).timestamp_created)), [])
        change(dict(action='remove', id=key, turn=self.ids[0]))
        self.assertEqual(len(markers()), 1)
        change(dict(action='remove', id=other, turn=self.ids[0]))
        self.assertEqual(markers(), [])

    def test_topic_live(self):
        from .dialog_intervals import curate
        feed = reverse('scroll_feed')
        key = change(dict(action='create', name='Measurements'))
        curate('Choose a receiver', [key], self.ids[32], self.ids[36])
        topic = DialogTopic.objects.get(pk=key)
        stray = Entry.objects.get(pk=self.ids[57])
        topic.links.create(turn=stray.pk, stamp=stray.timestamp_created, reason='measurements')
        params = dict(hours=24, topic=key)

        def turns(**extra):
            data = self.client.get(feed, dict(params, **extra)).json()
            self.assertEqual(data['sessionChoices'], ['left'])
            return [t['id'] for t in data['turns']]

        fixed = dict(start=int(time.time()) - 7200, until=int(time.time()))
        # Neither a keyword nor being the next turn constitutes membership.
        for options in ({}, fixed, dict(fixed, live=1), dict(interval=self.ids[32])):
            self.assertEqual(turns(**options), self.ids[32:37])
        change(dict(action='assign', id=key, turn=self.ids[38]))
        self.assertEqual(turns(), self.ids[32:37] + [self.ids[38]])
        change(dict(action='remove', id=key, turn=self.ids[38]))
        self.assertEqual(turns(), self.ids[32:37])

    def test_file_subtopic(self):
        from .dialog_intervals import curate
        from .models import DialogInterval
        root = change(dict(action='create', name='Equipment'))
        child = change(dict(action='create', name='Optics', parent=root))
        curate('Choose a lens', [root], self.ids[2], self.ids[6])
        interval = DialogInterval.objects.get(first=self.ids[2])
        parent = DialogTopic.objects.get(pk=root)
        parent.aliases = ['lens']
        parent.save()
        change(dict(action='assign', id=child, turn=self.ids[4]))
        register([dict(url='https://example.org/lens', title='Test images', topics=[root], turn_id=self.ids[4])])
        move = dict(action='move', id=root, target=child, intervals=[interval.pk], aliases=['lens'])
        with self.assertRaises(ValueError):
            change(move)
        change(dict(move, products=[parent.products.get().pk]))
        self.assertEqual(interval.links.filter(topic_id=child).count(), 5)
        self.assertFalse(interval.links.filter(topic_id=root).exists())
        self.assertEqual(catalogue(child)['artifacts'], catalogue(root)['artifacts'])
        self.assertEqual(DialogTopic.objects.get(pk=child).aliases, ['lens'])
        self.assertFalse(parent.products.exists())

    def test_subtopics(self):
        from .dialog_intervals import curate
        feed = reverse('scroll_feed')
        root = change(dict(action='create', name='Engineering'))
        one = change(dict(action='create', name='Design', parent=root))
        two = change(dict(action='create', name='Testing'))
        change(dict(action='parent', id=two, parent=root))
        curate('Choose a receiver', [one], self.ids[33], self.ids[39])
        curate('Measure sensitivity', [root, two], self.ids[55], self.ids[64])
        register([dict(url='https://example.org/a', title='Receiver diagram', topics=[one], turn_id=self.ids[34]),
                  dict(url='https://example.org/b', title='Sensitivity plot', topics=[root, two], turn_id=self.ids[56])])
        query = dict(hours=24, topic=root)
        data = self.client.get(feed, query).json()
        self.assertEqual(data['sessionChoices'], ['left', 'right'])
        self.assertEqual(len(data['turns']), 17)
        self.assertEqual(data['topics']['stats']['count'], 17)
        self.assertEqual(len(data['topics']['artifacts']), 2)
        self.assertEqual(len(catalogue(root)['artifacts']), 2)
        plot = data['topics']['timeline']
        self.assertEqual([s['count'] for s in plot['lanes'][root]], [7, 10])
        self.assertEqual(len(plot['artifacts']), 2)
        self.assertEqual(len(self.client.get(feed, dict(query, interval=self.ids[33])).json()['turns']), 7)
        child = self.client.get(feed, dict(query, topic=one)).json()
        self.assertEqual(child['sessionChoices'], ['left'])
        self.assertEqual(list(child['topics']['timeline']['lanes']), [one])
        self.assertEqual(len(child['topics']['artifacts']), 1)
        self.assertEqual(len(child['turns']), 7)
        left = self.client.get(feed, dict(query, session='left')).json()['topics']
        self.assertEqual(set(left['timeline']['lanes']), {root, one})
        self.assertEqual({t['id'] for t in left['items']}, {root, one})
        self.assertEqual(next(t['parent'] for t in left['items'] if t['id'] == one), root)
        for args in [dict(action='parent', id=one, parent=two), dict(action='parent', id=root, parent=root),
                     dict(action='discard', id=root), dict(action='merge', id=root, target=one)]:
            with self.assertRaises(ValueError):
                change(args)
        change(dict(action='parent', id=one, parent=None))
        self.assertEqual(self.client.get(feed, query).json()['sessionChoices'], ['right'])

    def test_topic_focus(self):
        from .dialog_intervals import curate
        first = change(dict(action='create', name='Design'))
        other = change(dict(action='create', name='Plans'))
        unrelated = Entry.objects.get(pk=self.ids[-1])
        unrelated.data['session_id'] = 'unrelated'
        unrelated.save(update_fields=['data'])
        curate('Choose a receiver', [first], self.ids[12], self.ids[16])
        curate('Arrange an inspection', [other], self.ids[18], self.ids[21])
        register([dict(url=f'https://example.org/{i}', title=f'Reference for turn {i}',
                       topics=[topic], turn_id=self.ids[i])
                  for i, topic in [(0,first), (12,first), (18,other), (44,first)]])
        feed = reverse('scroll_feed')
        query = dict(hours=1, session='left')
        overview = self.client.get(feed, query).json()['topics']['timeline']
        self.assertEqual(set(overview['lanes']), {first, other})
        self.assertEqual([r['turn'] for r in overview['artifacts']], [self.ids[12], self.ids[18]])
        self.assertEqual(overview['artifacts'][0]['intervals'], ['Choose a receiver'])
        data = self.client.get(feed, dict(query, topic=first)).json()
        topic = data['topics']
        self.assertEqual(data['sessionChoices'], ['left', 'right'])
        self.assertEqual(data['sessions']['left']['latest'], Entry.objects.get(pk=self.ids[16]).timestamp_created)
        self.assertEqual(self.client.get(feed, dict(query, topic=other)).json()['sessionChoices'], ['left'])
        self.assertIn('unrelated', self.client.get(feed, query).json()['sessionChoices'])
        self.assertEqual(list(topic['timeline']['lanes']), [first])
        self.assertEqual([row['id'] for row in data['turns']], self.ids[12:17])
        self.assertEqual(topic['stats']['count'], 5)
        self.assertEqual([r['turn'] for r in topic['timeline']['artifacts']], [self.ids[12]])
        self.assertEqual([r['turn'] for r in topic['artifacts']], [self.ids[12]])
        self.assertEqual(topic['artifacts'][0]['intervals'], ['Choose a receiver'])
        self.assertEqual(topic['artifacts'][0]['stamp'], Entry.objects.get(pk=self.ids[12]).timestamp_created)
        self.assertEqual(topic['artifacts'][0]['session'], 'test')

    def test_timeline(self):
        from .dialog_intervals import curate
        feed = reverse('scroll_feed')
        key = change(dict(action='create', name='Relay'))
        # Further prompts can arrive before an assistant sends a final reply.
        for row in Entry.objects.filter(pk__in=self.ids[1:10:2]):
            row.data['phase'] = 'commentary'
            row.save(update_fields=['data'])
        secondary = change(dict(action='create', name='Beacon', turn=self.ids[1]))
        # Even a day full of repeated phrases is not a reading recommendation.
        self.assertFalse(self.client.get(feed, {'hours':24}).json()['topics']['timeline']['lanes'])
        with self.assertRaises(ValueError):
            curate('Investigate signal drift', [key], self.ids[0], self.ids[1])
        with self.assertRaises(ValueError):
            curate('Different sessions', [key], self.ids[0], self.ids[42])
        curate('Investigate signal drift', [key, secondary], self.ids[0], self.ids[4])
        curate('Choose an antenna', [key], self.ids[6], self.ids[9])
        change(dict(action='remove', id=key, turn=self.ids[3]))
        curate('Explain the signal drift', [key, secondary], self.ids[0], self.ids[4])
        params = dict(hours='24', topic=key, interval=self.ids[0])
        data = self.client.get(feed, params).json()
        result = data['topics']
        self.assertEqual(len(result['timeline']['lanes'][key]), 2)
        self.assertEqual(result['interval']['last'], self.ids[4])
        self.assertEqual(result['interval']['title'], 'Explain the signal drift')
        self.assertEqual(result['interval']['topics'], [key, secondary])
        self.assertEqual(result['stats']['count'], 4)
        self.assertEqual([t['id'] for t in data['turns']], self.ids[:3] + [self.ids[4]])
        start = int(result['interval']['start'])
        response = self.client.get(feed, dict(hours='24', start=start, until=start+70)).json()
        self.assertEqual([t['id'] for t in response['turns']], self.ids[:2])
        self.assertFalse(response['topics']['timeline']['lanes'])

    def test_session_topics(self):
        feed = reverse('scroll_feed')
        shared = change(dict(action='create', name='Common', turn=self.ids[0]))
        change(dict(action='assign', id=shared, turn=self.ids[-1]))
        other = change(dict(action='create', name='Remote', turn=self.ids[-2]))
        change(dict(action='create', name='Rejected', turn=self.ids[1]))
        rejected = str(DialogTopic.objects.get(name='Rejected').pk)
        change(dict(action='remove', id=rejected, turn=self.ids[1]))
        register([dict(url='https://example.org/guide', title='Relay design',
                       topics=[shared], turn_id=self.ids[0])])
        # A search with no hits must still offer the topics of this session.
        left = self.client.get(feed, {'session':'left', 'q':'unrelated'}).json()['topics']
        self.assertEqual([(t['id'], t['count']) for t in left['items']], [(shared, 1)])
        self.assertIn(other, {t['id'] for t in left['catalogue']})
        right = self.client.get(feed, {'session':'right', 'topic':shared}).json()['topics']
        self.assertEqual({t['id'] for t in right['items']}, {shared, other})
        self.assertEqual(right['stats']['count'], 1)
        self.assertEqual(right['artifacts'], [])
        self.assertEqual(right['links'], {})
        both = self.client.get(feed, {'session':['left', 'right']}).json()['topics']
        self.assertEqual({t['id']:t['count'] for t in both['items']}, {shared:2, other:1})
        self.assertEqual(both['items'][0]['latest'], right['items'][0]['latest'])
        self.assertGreater(right['items'][0]['latest'], left['items'][0]['latest'])
        self.assertNotIn('catalogue', self.client.get(feed).json()['topics'])

    def test_private_history(self):
        self.assertFalse(DialogTopic.objects.exists())
        key = change(dict(action='create', name='Telemetry', turn=self.ids[0]))
        change(dict(action='assign', id=key, turn=self.ids[-2]))
        subject = DialogTopic.objects.get()
        key = str(subject.pk)
        feed = reverse('scroll_feed')
        history = self.client.get(feed, {'topic':key}).json()
        self.assertEqual(len(history['turns']), 2)
        self.assertEqual({t['session'] for t in history['turns']}, {'left', 'right'})
        self.assertEqual(history['topics']['artifacts'], [])
        self.assertEqual(history['topics']['links'], {'https://example.org/guide':'Reference'})
        self.assertEqual(history['topics']['stats']['sessions'], 2)
        item = dict(url='https://example.org/guide', title='Telemetry guide', topics=[key], turn_id=self.ids[0])
        register([item])
        register([dict(item, title='Bandwidth limits for lunar telemetry')])
        history = self.client.get(feed, {'topic':key}).json()['topics']
        self.assertEqual(history['artifacts'], [dict(url=item['url'], title='Bandwidth limits for lunar telemetry',
            turn=self.ids[0], stamp=Entry.objects.get(pk=self.ids[0]).timestamp_created, session='test', intervals=[])])
        with self.assertRaises(ValueError):
            register([dict(item, url='javascript:alert(1)')])
        with self.assertRaises(ValueError):
            register([dict(item, turn_id=self.ids[1])])
        change(dict(action='rename', id=key, name='Operations'))
        change(dict(action='remove', id=key, turn=self.ids[0]))
        self.assertEqual(catalogue(key)['artifacts'], [])
        with self.assertRaises(ValueError):
            register([item])
        other = change(dict(action='create', name='Measurements', turn=self.ids[-1]))
        self.assertFalse(subject.links.get(turn=self.ids[0]).accepted)
        self.assertEqual(DialogTopic.objects.get(pk=other).links.count(), 1)
        register([dict(item, topics=[other], turn_id=self.ids[-1])])
        change(dict(action='merge', id=other, target=key))
        self.assertTrue(subject.links.get(turn=self.ids[-1]).accepted)
        self.assertEqual(catalogue(key)['artifacts'][0]['turn'], self.ids[-1])
        self.client.force_login(get_user_model().objects.create_user('guest'))
        self.assertNotIn('topics', self.client.get(feed).json())
        self.assertEqual(self.client.get(feed, {'topic':key}).status_code, 400)
        self.assertEqual(self.client.post(reverse('scroll_topics'), {}).status_code, 403)
        change(dict(action='discard', id=key))
        self.assertFalse(DialogTopic.objects.filter(discarded=False).exists())
