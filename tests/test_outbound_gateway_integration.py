"""Integration: dashboard request builder -> real /out_bound -> mocked providers."""
import asyncio
import http.client
import importlib.util
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tornado.testing import AsyncHTTPTestCase, gen_test
import main

spec = importlib.util.spec_from_file_location('outbound_gateway_bridge_test', Path(__file__).resolve().parents[1] / 'scripts/dashboard_notification_request.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

ENV = {'WEBLINK_INBOUND_ID': 'synthetic-client', 'WEBLINK_INBOUND_PASSWORD': 'synthetic-password',
       'WEBLINK_ENABLE_DELIVERY': '1', 'KARADEN_PUSH_ACCESS_KEY': 'synthetic-key',
       'KARADEN_SECURITY_CODE': 'synthetic-code', 'KARADEN_API_URL': 'https://sms.example.invalid/send'}
SMS = {'kind': 'sms', 'phone': '09000000000', 'text': 'synthetic SMS', 'action': 'send'}
APNS = {'kind': 'apns', 'loginid': 'synthetic-merchant', 'environment': 'production',
        'text': 'synthetic OA text', 'action': 'preview'}


class DashboardOutboundTests(AsyncHTTPTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.db = MagicMock()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.env.stop()

    def get_app(self):
        return main.Application(database=self.db)

    def inbound(self, settings, payload):
        def connect(_host, _port, **kwargs):
            return http.client.HTTPConnection('127.0.0.1', self.get_http_port(), **kwargs)
        return bridge.post_out_bound(settings, payload, connect)

    @gen_test
    async def test_sms_goes_through_real_handler_auth_validation_and_existing_sender(self):
        provider = MagicMock(return_value=SimpleNamespace(content=b'{"status":"100","messageId":"synthetic-id"}'))
        with patch('main.requests.post', provider):
            result = await asyncio.to_thread(bridge.execute, SMS, ENV, inbound=self.inbound)
        self.assertEqual(result['request_path'], '/out_bound')
        self.assertEqual(result['out_bound_response']['response'], 'ok')
        self.assertEqual(result['outcome'], 'accepted')
        provider.assert_called_once()
        self.assertEqual(provider.call_args.args, (ENV['KARADEN_API_URL'],))
        self.assertEqual(provider.call_args.kwargs['data'], {'Token': ENV['KARADEN_PUSH_ACCESS_KEY'],
            'SecurityCode': ENV['KARADEN_SECURITY_CODE'], 'To': SMS['phone'],
            **{field: SMS['text'] for field in ['DocomoMessage', 'SoftbankMessage', 'RakutenMessage', 'AuMessage', 'OptionMessage']}})

    @gen_test
    async def test_wrong_inbound_credentials_never_reach_provider(self):
        with patch('main.requests.post') as provider:
            result = await asyncio.to_thread(bridge.execute, SMS, ENV | {'WEBLINK_INBOUND_PASSWORD': 'wrong'}, inbound=self.inbound)
        self.assertEqual(result['outcome'], 'rejected')
        self.assertEqual(result['out_bound_response']['response'], 'fail')
        provider.assert_not_called()

    @gen_test
    async def test_delivery_disabled_is_not_bypassed_by_dashboard(self):
        with patch.dict(os.environ, {'WEBLINK_ENABLE_DELIVERY': '0'}), patch('main.requests.post') as provider:
            result = await asyncio.to_thread(bridge.execute, SMS, ENV, inbound=self.inbound)
        self.assertEqual(result['http_status'], 503)
        self.assertEqual(result['error'], 'out_bound_delivery_disabled')
        provider.assert_not_called()

    @gen_test
    async def test_provider_201_remains_a_rejection_after_normal_outbound_response(self):
        with patch('main.requests.post', return_value=SimpleNamespace(content=b'{"status":"201"}')):
            result = await asyncio.to_thread(bridge.execute, SMS, ENV, inbound=self.inbound)
        self.assertEqual(result['out_bound_response']['result'], 'ok')
        self.assertEqual(result['outcome'], 'rejected')
        self.assertEqual(result['error'], 'karaden_authentication_failed')

    @gen_test
    async def test_apns_loginid_is_resolved_inside_real_handler_and_uses_oa_sender(self):
        tokens = [format(i, '064x') for i in range(11)]
        record = {'apple_notif_token_array': tokens, 'sound_setting': '2'}
        cursor = MagicMock()
        cursor.__iter__.side_effect = lambda: iter([record])
        self.db.MerchantBaseData.find.return_value.limit.return_value = cursor
        completed, lock, sent = threading.Event(), threading.Lock(), []
        client = MagicMock()
        def send(token, body, **kwargs):
            with lock:
                sent.append((token, body, kwargs))
                if len(sent) == len(tokens): completed.set()
            return SimpleNamespace(status=200)
        client.send_message.side_effect = send
        reader = lambda *_: record
        preview = bridge.execute(APNS, ENV, merchant_reader=reader)
        with patch('main.new_apns_client', return_value=client) as factory:
            result = await asyncio.to_thread(bridge.execute, APNS | {'action': 'send', 'expected_snapshot': preview['_snapshot']},
                                             ENV, merchant_reader=reader, inbound=self.inbound)
            self.assertTrue(await asyncio.to_thread(completed.wait, 3))
        self.assertEqual(result['outcome'], 'submitted')
        self.assertEqual(result['out_bound_response']['notification_target_count'], 11)
        self.db.MerchantBaseData.find.assert_called_once_with({'loginid': APNS['loginid']},
            {'_id': 0, 'apple_notif_token_array': 1, 'sound_setting': 1}, max_time_ms=3000)
        self.assertEqual({x[0] for x in sent}, set(tokens))
        self.assertTrue(all(x[1] == APNS['text'] for x in sent))
        self.assertTrue(all(x[2]['sound'] == 'type12.aif' for x in sent))
        self.assertEqual(factory.call_count, 11)
        self.assertTrue(all(c.args == ('OA', False) for c in factory.call_args_list))
        for coll in [self.db.MerchantBaseData, self.db.OrderData, self.db.OrderActionData]:
            coll.insert_one.assert_not_called()
            coll.update_one.assert_not_called()

    @gen_test
    async def test_changed_recipient_snapshot_stops_inside_handler_before_send(self):
        record = {'apple_notif_token_array': ['a' * 64], 'sound_setting': '1'}
        cursor = MagicMock()
        cursor.__iter__.return_value = iter([record | {'apple_notif_token_array': ['b' * 64]}])
        self.db.MerchantBaseData.find.return_value.limit.return_value = cursor
        preview = bridge.execute(APNS, ENV, merchant_reader=lambda *_: record)
        with patch('main.new_apns_client') as provider:
            result = await asyncio.to_thread(bridge.execute, APNS | {'action': 'send', 'expected_snapshot': preview['_snapshot']},
                                             ENV, merchant_reader=lambda *_: record, inbound=self.inbound)
        self.assertEqual(result['http_status'], 409)
        self.assertEqual(result['out_bound_response']['response'], 'merchant_targets_changed_preview_again')
        provider.assert_not_called()
