"""Synthetic exchanges only. No network or external account required."""
import io
import json
import time
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from . import dialog_curation as c, dialog_intervals, dialog_artifacts, scroll_tags
from .dialog_context import CURRENT_DIALOG_CONTEXT, DIALOG_TAG
from .models import (AppLog, Context, DialogArtifact, DialogInterval, DialogReview,
                     DialogTopic, DialogTurnTag, Entry, Tag)
from .scroll_topics import change


class ReviewTests(TestCase):
    def write(self, role, content, **data):
        stamp = self.start + len(self.rows)
        row = Entry.objects.create(
            id=str(uuid4()), context=self.context, kind='memory', content=content,
            timestamp_created=stamp, timestamp_modified=stamp,
            data={**dict(role=role, hostname='lab', client='test', session_id='instrument'), **data})
        Tag.objects.create(entry=row, tag_name=DIALOG_TAG)
        self.rows.append(row)
        return row

    def setUp(self):
        self.start = time.time() - 1600
        self.context, _ = Context.objects.get_or_create(name=CURRENT_DIALOG_CONTEXT, defaults=dict(
            timestamp_created=self.start, timestamp_modified=self.start))
        self.rows = []
        self.write('user', 'How should the mirror be aligned?')
        self.write('assistant', 'Temporary commentary', phase='commentary')
        self.write('assistant', 'Try two positions and compare radial distortion. '
                   'Measure the spacing of reference marks across the entire field of view, '
                   'then calculate the error relative to the known target. Keep exposure and '
                   'focus fixed so that only the mirror angle changes between photographs.')
        self.write('user', 'Which alignment gives a sharper image?')
        self.write('assistant', '::browser-complete{title="browser noise"}')
        self.url = 'https://example.org/alignment'
        self.write('assistant', 'The center is sharper. The outer edges have much less detail and lower contrast '
                   'in the second position, even after correcting for illumination. For a full '
                   'field image the first position gives the best compromise between sharpness '
                   'and uniformity across the target. '
                   'The change in angle cut the measured edge distortion by nearly half in the first position. '
                   f'[Measurements]({self.url})')
        self.topic = int(change(dict(action='create', name='Optical instruments')))
        self.result = dict(
            intervals=[dict(first=1, last=4, topics=[self.topic], title='Measuring mirror distortion')],
            tags=[dict(turn=2, tag='Design')],
            artifacts=[dict(link=1, title='Mirror alignment measurements', topics=[self.topic])])

    def packet(self):
        group, = c.pending(1, time.time())
        return c.pack(group)

    def test_review_and_late_reply(self):
        packet = self.packet()
        self.assertNotIn('browser noise', packet.prompt)
        self.assertNotIn('Temporary commentary', packet.prompt)
        self.assertNotIn(self.url, packet.prompt)
        self.assertNotIn(self.rows[0].pk, packet.prompt)
        preview = c.apply(packet, self.result, dry_run=True)
        self.assertFalse(DialogReview.objects.exists())
        self.assertFalse(DialogInterval.objects.exists())
        self.assertEqual(preview, c.apply(packet, self.result))
        self.assertEqual(preview, dict(intervals=1, topics=0, tags=1, artifacts=1, exchanges=2, skipped=0))
        self.assertEqual(DialogArtifact.objects.get().turn, self.rows[-1].id)
        self.assertEqual(DialogTurnTag.objects.get().turn, self.rows[2].id)
        self.assertFalse(c.pending(1, time.time()))
        with self.assertRaises(ValueError):
            c.apply(packet, self.result)
        self.write('assistant', 'Late response')
        self.assertEqual(c.apply(self.packet(), self.result)['exchanges'], 1)
        self.assertEqual(DialogInterval.objects.count(), 1)
        self.assertEqual(DialogReview.objects.count(), 2)

    def test_repeated_emphasized_destination(self):
        self.write('assistant', f'**[Full report]({self.url})**.')
        packet = self.packet()
        self.assertEqual([url for _, url in packet.links.values()], [self.url, self.url])
        self.result['artifacts'].append(dict(self.result['artifacts'][0], link=2))
        self.assertEqual(c.apply(packet, self.result)['artifacts'], 1)
        self.assertEqual(DialogArtifact.objects.get().url, self.url)

    def test_edit_before_long_reviewed_tail(self):
        for i in range(5):
            self.write('user', 'What happened in the next trial?')
            self.write('assistant', 'Detailed measurements. ' * 100)
        empty = dict(intervals=[], tags=[], artifacts=[])
        self.assertEqual(c.apply(self.packet(), empty)['exchanges'], 7)
        row = self.rows[2]
        row.timestamp_modified = time.time()
        row.content += ' Revised measurement.'
        row.save()
        packet = self.packet()
        self.assertIn('Revised measurement', packet.prompt)
        self.assertNotIn('Detailed measurements', packet.prompt)
        self.assertEqual(c.apply(packet, empty)['exchanges'], 1)
        self.assertFalse(c.pending(1, time.time()))

    def test_protect_reader_and_existing_work(self):
        packet = self.packet()
        dialog_intervals.curate('Manual decision', [self.topic], self.rows[0].pk, self.rows[-1].pk)
        dialog_artifacts.register([dict(url=self.url, title='Original product', turn_id=self.rows[-1].id,
                                        topics=[self.topic])])
        scroll_tags.set_tag(self.rows[2].id, 'Design', False, reader=True)
        self.assertEqual(json.loads(self.packet().prompt)['turns'][0]['filed'], [self.topic])
        self.assertEqual(c.apply(packet, self.result)['skipped'], 3)
        self.assertEqual(DialogInterval.objects.get().title, 'Manual decision')
        self.assertEqual(DialogArtifact.objects.get().title, 'Original product')
        self.assertFalse(DialogTurnTag.objects.get().accepted)

    def test_constraints(self):
        self.write('assistant', 'See https://example.org/download?X-Amz-Signature=hidden_value')
        self.write('assistant', 'Password=never_show_this')
        self.write('peer', 'Private peer input')
        self.write('assistant', 'Work triggered by a peer')
        packet = self.packet()
        for forbidden in ('Private peer', 'triggered by a peer', 'never_show_this', 'hidden_value'):
            self.assertNotIn(forbidden, packet.prompt)
        self.assertEqual(len(packet.links), 1)
        self.result['tags'] = [dict(turn=2, tag='Handoff'), dict(turn=-1, tag='Status')]
        self.result['artifacts'][0]['link'] = 17
        change(dict(action='remove', id=str(self.topic), turn=self.rows[0].pk))
        self.assertEqual(c.apply(packet, self.result)['skipped'], 4)
        self.assertFalse(DialogInterval.objects.exists())
        self.assertFalse(DialogArtifact.objects.exists())
        self.assertFalse(DialogTurnTag.objects.exists())

    def test_new_subject_and_context(self):
        c.apply(self.packet(), dict(intervals=[], artifacts=[], tags=[]))
        self.write('user', 'How does the focal plane affect this?')
        self.write('assistant', 'Both positions can be compared at equal distance. '
                   'First record the location of the focal plane before tilting the mirror. '
                   'Then sample five points at equal distance from the center of the detector. '
                   'Repeat those measurements at each of three focus settings. Look for a '
                   'systematic difference between the top and bottom of each image. If the '
                   'tilt is significant, one side will improve while the other gets worse. '
                   'The focus setting for the whole detector gives a useful cross check.')
        packet = self.packet()
        self.result['intervals'][0].update(last=6, topics=[], new_topic='Focal plane alignment')
        outcome = c.apply(packet, self.result)
        self.assertEqual(outcome['topics'], 1)
        self.assertEqual(outcome['intervals'], 1)
        self.assertEqual(outcome['exchanges'], 1)
        self.assertEqual(outcome['tags'], 0)
        self.assertEqual(DialogTopic.objects.count(), 2)

    def test_small_requests(self):
        self.write('peer', 'Boundary')
        for i in range(3):
            self.write('user', 'Adjust the spacing please')
            self.write('assistant', 'Done')
        packet = c.pack(c.pending(1, time.time())[0])
        outcome = c.apply(packet, dict(
            intervals=[dict(first=1, last=6, topics=[], new_topic='Adjusting spacing',
                            title='Adjust spacing on the page')],
            tags=[dict(turn=1, tag='Decision'), dict(turn=2, tag='Design')], artifacts=[]))
        self.assertEqual(outcome['skipped'], 3)
        self.assertEqual(DialogTopic.objects.count(), 1)
        self.assertFalse(DialogTurnTag.objects.exists())

    @patch('tjai_app.dialog_curation.review')
    def test_metered_failure(self, review):
        from types import SimpleNamespace
        review.side_effect = c.ModelError(SimpleNamespace(input_tokens=900, output_tokens=4800))
        output = io.StringIO()
        with self.assertRaises(CommandError):
            call_command('curate_dialog', apply=True, stdout=output)
        self.assertEqual(json.loads(output.getvalue())['output_tokens'], 4800)
        self.assertFalse(DialogReview.objects.exists())

    @patch('tjai_app.dialog_curation.review')
    def test_resumable_and_quiet(self, review):
        output = io.StringIO()
        call_command('curate_dialog', stdout=output)
        review.assert_not_called()
        review.side_effect = RuntimeError('private payload')
        with self.assertRaises(CommandError):
            call_command('curate_dialog', apply=True, stdout=output)
        self.assertFalse(DialogReview.objects.exists())
        self.assertNotIn('private payload', AppLog.objects.get(source='curate_dialog').message)
        review.side_effect = None
        review.return_value = self.result, 900, 125
        call_command('curate_dialog', apply=True, stdout=output)
        call_command('curate_dialog', apply=True, stdout=output)
        self.assertEqual(review.call_count, 2)
        self.assertNotIn('mirror', output.getvalue().lower())
        self.assertNotIn(self.rows[0].id, output.getvalue())
