"""Exercise the private composer against an isolated directory and mailbox."""
from datetime import timedelta
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from . import comms, services
from .comms_models import LLMDelivery, LLMSession
from .dialog import record_dialog
from .models import Entry
from .scroll_prompts import targets


class PromptTest(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('writer')
        self.client.force_login(self.owner)
        self.url = reverse('scroll_prompt')
        self.native = str(uuid4())
        self.session = comms.register_session(self.native, 'alpha', 'desktop', 'claude',
                                              delivery='claude_socket')['id']
        self.body = dict(target=self.session, request=str(uuid4()), text='  Long draft\n\n' + 'abc ' * 8000)

    def post(self, **changes):
        return self.client.post(self.url, {**self.body, **changes}, content_type='application/json')

    def test_delivery(self):
        self.assertContains(self.client.get(reverse('scroll')), 'name="scroll-compose"')
        response = self.post()
        self.assertEqual(response.status_code, 200)
        receipt = response.json()
        self.assertEqual(self.post().json(), receipt)
        self.assertEqual(self.post(text='changed').status_code, 409)
        msg, = async_to_sync(comms.wait_messages)(self.session, wait_seconds=0)
        turn = receipt['id']
        self.assertEqual(msg['message_id'], turn)
        self.assertIn(turn, msg['content'])
        self.assertNotIn('Long draft', msg['content'])
        self.assertTrue(comms.record_delivery(self.session, turn, 'uncertain', claim=True)['claimed'])
        self.assertFalse(comms.record_delivery(self.session, turn, 'uncertain', claim=True)['claimed'])
        comms.record_delivery(self.session, turn, 'written_to_transport')
        content = f"Another Claude session sent a message: [TJAI peer {turn}]\n{msg['content']}"
        result = record_dialog(dict(role='user', content=content, client='claude-code',
            hostname='desktop', session_id=self.native))
        self.assertEqual(result['entry_id'], turn)
        checked = services.get_entry(turn)
        self.assertEqual(checked['scroll_prompt_for'], self.session)
        self.assertEqual(checked['content'], self.body['text'])
        self.assertEqual(checked['data']['role'], 'user')
        comms.acknowledge_message(self.session, turn)
        self.assertEqual(Entry.objects.filter(data__session_id=self.native).count(), 1)
        feed = self.client.get(reverse('scroll_feed'), dict(receipt=turn, session='alpha')).json()
        self.assertEqual(feed['promptReceipt']['state'], 'acknowledged')
        self.assertIn(turn, [r['id'] for r in feed['turns']])
        self.assertIn(self.session, [s['id'] for s in feed['promptTargets']])
        Entry.objects.filter(pk=turn).update(content='edited')
        self.assertNotIn('scroll_prompt_for', services.get_entry(turn))

    def test_guards(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post(self.url, self.body, content_type='application/json').status_code, 403)
        self.assertEqual(self.post(text='  ').status_code, 400)
        self.assertEqual(self.post(target='alpha').status_code, 400)
        unknown = comms.register_session(str(uuid4()), 'reader', 'desktop', 'unknown')['id']
        self.assertEqual(self.post(target=unknown).status_code, 409)
        self.client.force_login(get_user_model().objects.create_user('visitor'))
        self.assertNotContains(self.client.get(reverse('scroll')), 'name="scroll-compose"')
        self.assertNotIn('promptTargets', self.client.get(reverse('scroll_feed')).json())
        self.assertEqual(self.post().status_code, 403)
        self.assertFalse(LLMDelivery.objects.filter(recipient_id=self.session).exists())

    def test_health(self):
        from .models import SysConfig
        SysConfig.objects.update_or_create(key='gmail_addon_api_key', defaults=dict(
            value='synthetic', timestamp_modified=1))
        route = reverse('dialog_recorder')
        payload = dict(host='test', oldest=1, pending=1, errors=1, rejected=0)
        self.assertEqual(self.client.post(route, payload, content_type='application/json').status_code, 401)
        self.assertEqual(self.client.post(route, payload, content_type='application/json',
            HTTP_AUTHORIZATION='Bearer synthetic').status_code, 200)
        data = self.client.get(reverse('scroll_health'), {'detail':'1'}).json()
        self.assertTrue(data['warning'])
        self.assertEqual(data['hosts'][0]['pending'], 1)
        self.client.force_login(get_user_model().objects.create_user('outsider'))
        self.assertEqual(self.client.get(reverse('scroll_health')).status_code, 403)

    def test_exact_session(self):
        turn = self.post().json()['id']
        with self.assertRaises(ValueError):
            comms.send_message(comms.SCROLL_SENDER, 'fake', str(uuid4()), recipient_id=self.session)
        with self.assertRaises(ValueError):
            comms.heartbeat_session(comms.SCROLL_SENDER)
        comms.heartbeat_session(self.session, 'offline')
        other = comms.register_session(str(uuid4()), 'alpha', 'desktop', 'codex', delivery='codex_app_server')
        self.assertNotIn(self.session, [s['id'] for s in targets()])
        self.assertEqual(comms.get_messages(other['id']), [])
        self.assertEqual(self.post(request=str(uuid4())).status_code, 409)
        self.assertEqual(self.post().json()['id'], turn)
        delivery = LLMDelivery.objects.get(message_id=turn)
        delivery.message.created_at = timezone.now() - timedelta(minutes=6)
        delivery.message.save()
        self.assertEqual(self.post().json()['state'], 'pending')
        self.assertTrue(comms.record_delivery(self.session, turn, 'uncertain', claim=True)['claimed'])

    def test_restart_between_poll_and_send(self):
        destination = dict(name='alpha', host='desktop')
        comms.heartbeat_session(self.session, 'offline')
        comms.register_session(str(uuid4()), 'alpha', 'laptop', 'codex', delivery='codex_app_server')
        self.assertEqual(self.post(destination=destination).status_code, 409)
        new = comms.register_session(str(uuid4()), 'alpha', 'desktop', 'codex', delivery='codex_app_server')
        other = comms.register_session(str(uuid4()), 'alpha', 'desktop', 'claude', delivery='claude_socket')
        self.assertEqual(self.post(destination=destination).status_code, 409)
        comms.heartbeat_session(other['id'], 'offline')
        result = self.post(destination=destination).json()
        self.assertEqual(result['target'], new['id'])
        self.assertEqual(result['destination'], destination)
        self.assertEqual(Entry.objects.get(pk=result['id']).data['session_id'], new['native_id'])
        comms.heartbeat_session(new['id'], 'offline')
        comms.heartbeat_session(other['id'], 'idle')
        self.assertEqual(self.post(destination=destination, target=other['id']).json(), result)
        self.assertEqual(LLMDelivery.objects.filter(message_id=result['id']).count(), 1)

    def test_cancel_and_long_prompt(self):
        turn = self.post(text='example ' * 15000).json()['id']
        result = self.client.post(self.url, {'cancel':turn}, content_type='application/json')
        self.assertEqual(result.json()['state'], 'cancelled')
        self.assertFalse(comms.record_delivery(self.session, turn, 'uncertain', claim=True)['claimed'])
