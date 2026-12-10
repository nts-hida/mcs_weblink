import importlib.util
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from dashboard_core import DashboardError
from notification_dashboard import NotificationTests, SENDER, invoke_sender

spec = importlib.util.spec_from_file_location('notification_request_test', Path(__file__).resolve().parents[1] / 'scripts/dashboard_notification_request.py')
request_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(request_tool)

APNS = {'kind': 'apns', 'loginid': 'synthetic-merchant', 'environment': 'production', 'text': 'synthetic text'}
SMS = {'kind': 'sms', 'phone': '09000000000', 'text': 'synthetic text'}


def wait_job(service, user, job):
    for _ in range(400):
        result = service.status(user, job['job_id'])
        if result['state'] == 'completed':
            return result
        time.sleep(.005)
    raise AssertionError('Test job did not complete')


def fake_sender(payload):
    return {'outcome': 'preview' if payload['action'] == 'preview' else 'accepted',
            'operation': payload['kind'], 'target_count': 1, '_snapshot': 'synthetic-snapshot'}


class JobTests(unittest.TestCase):
    def setUp(self):
        self.sender = MagicMock(side_effect=fake_sender)
        self.clock = [0]
        self.service = NotificationTests(True, self.sender, lambda: self.clock[0])
        self.addCleanup(self.service.close)

    def plan(self, user='operator', payload=APNS):
        job = self.service.preview(user, payload)
        return wait_job(self.service, user, job)['result']['confirmation_id']

    def test_preview_is_not_send_and_hides_snapshot_and_inputs(self):
        job = self.service.preview('operator', APNS)
        result = wait_job(self.service, 'operator', job)
        self.sender.assert_called_once_with(APNS | {'action': 'preview'})
        encoded = json.dumps(result)
        for value in ['synthetic-snapshot', 'synthetic-merchant', 'synthetic text']:
            self.assertNotIn(value, encoded)
        self.assertIn('confirmation_id', result['result'])

    def test_explicit_confirmation_is_single_use_and_bound_to_user(self):
        plan = self.plan()
        for who, payload in [('other', {'confirmation_id': plan, 'confirmed': True}),
                             ('operator', {'confirmation_id': plan, 'confirmed': False}),
                             ('operator', {'confirmation_id': plan, 'confirmed': True, 'phone': 'changed'})]:
            with self.assertRaises(DashboardError):
                self.service.send(who, payload)
        job = self.service.send('operator', {'confirmation_id': plan, 'confirmed': True})
        self.assertEqual(wait_job(self.service, 'operator', job)['result']['outcome'], 'accepted')
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.sender.call_args.args[0], APNS | {'action': 'send', 'expected_snapshot': 'synthetic-snapshot', 'expected_target_count': 1})
        with self.assertRaises(DashboardError):
            self.service.send('operator', {'confirmation_id': plan, 'confirmed': True})
        with self.assertRaises(DashboardError):
            self.service.status('other', job['job_id'])

    def test_expiry_and_disabled_mode_never_send(self):
        plan = self.plan(payload=SMS)
        self.clock[0] = 121
        with self.assertRaises(DashboardError):
            self.service.send('operator', {'confirmation_id': plan, 'confirmed': True})
        self.service.enabled = False
        with self.assertRaises(DashboardError):
            self.service.preview('operator', SMS)
        self.assertEqual(self.sender.call_count, 1)

    def test_jobs_are_bounded_and_do_not_block_status(self):
        release = threading.Event()
        self.sender.side_effect = lambda p: (release.wait(2), fake_sender(p))[1]
        try:
            one = self.service.preview('operator', SMS)
            self.service.preview('operator', SMS)
            self.assertEqual(self.service.status('operator', one['job_id'])['state'], 'running')
            with self.assertRaises(DashboardError):
                self.service.preview('operator', SMS)
        finally:
            release.set()
            wait_job(self.service, 'operator', one)

    def test_send_transport_failure_is_unknown_without_retry_or_secret_echo(self):
        plan = self.plan(payload=SMS)
        self.sender.side_effect = RuntimeError('private recipient and message')
        result = wait_job(self.service, 'operator', self.service.send('operator', {'confirmation_id': plan, 'confirmed': True}))
        self.assertEqual(result['result'], {'outcome': 'unknown', 'error': 'test_sender_unavailable'})
        self.assertEqual(self.sender.call_count, 2)
        self.assertNotIn('private', json.dumps(result))

    def test_invalid_requests_and_client_chosen_commands_are_refused(self):
        for changes in [{'kind': 'fcm'}, {'command': 'shell'}, {'environment': 'other'}, {'loginid': {'$ne': None}}]:
            with self.assertRaises(DashboardError):
                self.service.preview('operator', APNS | changes)
        self.sender.assert_not_called()


class SenderTests(unittest.TestCase):
    def test_fixed_unprivileged_command_and_stdin_only_recipients(self):
        completed = MagicMock(returncode=0, stdout=b'{"outcome":"preview"}')
        with patch('notification_dashboard.subprocess.run', return_value=completed) as run:
            self.assertEqual(invoke_sender(SMS), {'outcome': 'preview'})
        self.assertEqual(run.call_args.args[0], SENDER)
        self.assertEqual(json.loads(run.call_args.kwargs['input']), SMS)
        self.assertNotIn(SMS['phone'], str(run.call_args.args))
        self.assertNotIn(SMS['text'], str(run.call_args.args))
        self.assertNotIn('shell', run.call_args.kwargs)

    def test_apns_send_posts_normal_outbound_request_and_never_sends_directly(self):
        merchant = {'apple_notif_token_array': ['a' * 64], 'sound_setting': '1'}
        reader = MagicMock(return_value=merchant)
        apns = MagicMock(return_value={'outcome': 'preview', 'target_count': 1, 'operation': 'apns'})
        inbound = MagicMock(return_value=(200, {'result': 'ok', 'response': 'ok', 'notification_target_count': 1}))
        result = request_tool.execute(APNS | {'action': 'preview'}, {}, reader, apns, inbound=inbound)
        snapshot = result['_snapshot']
        inbound.assert_not_called()
        result = request_tool.execute(APNS | {'action': 'send', 'expected_snapshot': snapshot}, {}, reader, apns, inbound=inbound)
        self.assertEqual(result['outcome'], 'submitted')
        self.assertTrue(all(call.kwargs['send'] is False for call in apns.call_args_list))
        inbound.assert_called_once_with({}, {'class': 'A', 'mode': '2', 'title': 'TO_OA_MESSAGE',
            'merchant_loginid': APNS['loginid'], 'body': APNS['text'], 'recipient_fingerprint': snapshot})
        reader.return_value = merchant | {'apple_notif_token_array': ['b' * 64]}
        inbound.reset_mock()
        with self.assertRaises(request_tool.ToolError):
            request_tool.execute(APNS | {'action': 'send', 'expected_snapshot': snapshot}, {}, reader, apns, inbound=inbound)
        inbound.assert_not_called()

    def test_sms_send_only_calls_outbound_and_interprets_its_provider_response(self):
        sms = MagicMock(return_value={'outcome': 'preview', 'target_count': 1, 'operation': 'sms'})
        inbound = MagicMock(return_value=(200, {'result': 'ok', 'response': 'ok', 'karaden_status': '100', 'karaden_message_id': 'synthetic-id'}))
        result = request_tool.execute(SMS | {'action': 'send'}, {}, sms=sms, inbound=inbound)
        self.assertEqual(result['outcome'], 'accepted')
        sms.assert_called_once_with({}, SMS['phone'], SMS['text'], send=False)
        inbound.assert_called_once_with({}, {'class': 'K', 'mode': '2', 'body': SMS['text'], 'distribution_list': [{'number': SMS['phone']}]})

    def test_outbound_delivery_guard_and_auth_errors_are_not_bypassed(self):
        for status, response, expected in [(503, {'response': 'delivery_disabled'}, 'out_bound_delivery_disabled'),
                                           (200, {'result': 'fail', 'response': 'fail'}, 'out_bound_request_rejected')]:
            result = request_tool.execute(SMS | {'action': 'send'}, {}, inbound=lambda *_: (status, response))
            self.assertEqual(result['outcome'], 'rejected')
            self.assertEqual(result['error'], expected)
            self.assertEqual(result['request_path'], '/out_bound')

    def test_fixed_local_nginx_post_uses_normal_inbound_auth_no_test_override(self):
        connection = MagicMock()
        connection.getresponse.return_value.status = 200
        connection.getresponse.return_value.read.return_value = b'{"result":"ok","response":"ok","karaden_status":"100","password":"not-public"}'
        factory = MagicMock(return_value=connection)
        settings = {'WEBLINK_INBOUND_ID': 'synthetic-id', 'WEBLINK_INBOUND_PASSWORD': 'synthetic-password'}
        status, response = request_tool.post_out_bound(settings, {'class': 'K', 'mode': '2'}, factory)
        factory.assert_called_once_with('127.0.0.1', 8080, timeout=20)
        args = connection.request.call_args
        self.assertEqual(args.args, ('POST', '/out_bound'))
        self.assertEqual(json.loads(args.kwargs['body']), {'class': 'K', 'mode': '2', 'id': 'synthetic-id', 'password': 'synthetic-password'})
        self.assertEqual(args.kwargs['headers'], {'Content-Type': 'application/json'})
        self.assertNotIn('password', response)
        connection.close.assert_called_once()

    def test_preview_accepts_eleven_and_large_token_sets_without_provider_calls(self):
        for count in [11, 1000]:
            merchant = {'apple_notif_token_array': [format(i, '064x') for i in range(count)], 'sound_setting': '1'}
            result = request_tool.execute(APNS | {'action': 'preview'}, {}, merchant_reader=lambda *_: merchant)
            self.assertEqual(result['outcome'], 'preview')
            self.assertTrue(result['dry_run'])
            self.assertEqual(result['target_count'], count)
            self.assertEqual(result['results'], [])

    def test_invalid_loginid_refused_before_db_and_sms_maps_exact_input(self):
        reader = MagicMock()
        with self.assertRaises(request_tool.ToolError):
            request_tool.execute(APNS | {'loginid': {'$ne': None}, 'action': 'preview'}, {}, reader)
        reader.assert_not_called()
        sms = MagicMock(return_value={'outcome': 'preview'})
        request_tool.execute(SMS | {'action': 'preview'}, {}, sms=sms)
        sms.assert_called_once_with({}, SMS['phone'], SMS['text'], send=False)


if __name__ == '__main__':
    unittest.main()
