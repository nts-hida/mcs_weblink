import json
import os
import unittest
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tornado.testing import AsyncHTTPTestCase

import main
from apns_client import APNsError


ENV = {
    'WEBLINK_INBOUND_ID': 'test-client',
    'WEBLINK_INBOUND_PASSWORD': 'test-password',
    'WEBLINK_ENABLE_DELIVERY': '1',
    'KARADEN_PUSH_ACCESS_KEY': 'test-sms-token',
    'KARADEN_SECURITY_CODE': 'test-security-code',
    'KARADEN_API_URL': 'https://example.invalid/sms',
    'FIREBASE_SERVER_KEY': 'test-fcm-key',
    'FIREBASE_LEGACY_API_URL': 'https://example.invalid/fcm',
}


class GatewayTests(AsyncHTTPTestCase):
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

    def post(self, **changes):
        payload = {'id': 'test-client', 'password': 'test-password',
                   'class': 'K', 'mode': '2', 'title': '', 'body': 'private text',
                   'distribution_list': [{'number': 'test-destination'}]}
        payload.update(changes)
        response = self.fetch('/out_bound', method='POST', body=json.dumps(payload))
        return response, json.loads(response.body)

    def test_get_is_side_effect_free(self):
        with patch('main.requests.post') as post, patch('main.new_apns_client') as apns:
            response = self.fetch('/out_bound')
        self.assertEqual(response.code, 200)
        self.assertEqual(response.body.decode(), "I don't have get scheme.")
        post.assert_not_called()
        apns.assert_not_called()
        self.db.OrderData.find_one.assert_not_called()

    def test_authentication_failure_keeps_legacy_json(self):
        with patch('main.requests.post') as post:
            response, body = self.post(password='wrong')
        self.assertEqual(response.code, 200)
        self.assertEqual((body['result'], body['response']), ('fail', 'fail'))
        self.assertEqual(set(body), {'result', 'response', 'return_class', 'mode',
                                    'process_date', 'karaden_status', 'karaden_message_id'})
        post.assert_not_called()

    def test_delivery_disabled_blocks_provider_and_database(self):
        with patch.dict(os.environ, {'WEBLINK_ENABLE_DELIVERY': '0'}), patch('main.requests.post') as post:
            response, body = self.post(mode='1', order_id='a' * 24)
        self.assertEqual(response.code, 503)
        self.assertEqual(body['response'], 'delivery_disabled')
        post.assert_not_called()
        self.db.OrderData.find_one.assert_not_called()

    def test_legacy_validation_codes(self):
        cases = [({'class': 'X'}, '1000'), ({'mode': 'X'}, '1001'),
                 ({'body': ''}, '1002'), ({'mode': '1', 'order_id': ''}, '1003'),
                 ({'distribution_list': []}, '1005')]
        with patch('main.requests.post') as post:
            for change, expected in cases:
                with self.subTest(change=change):
                    response, body = self.post(**change)
                    self.assertEqual(response.code, 200)
                    self.assertEqual(body['response'], expected)
        post.assert_not_called()

    def test_missing_order_and_missing_status(self):
        self.db.OrderData.find_one.return_value = None
        _, body = self.post(mode='1', order_id='a' * 24)
        self.assertEqual(body['response'], '1006')
        self.db.OrderData.find_one.return_value = {'_id': 'test-order'}
        _, body = self.post(mode='1', order_id='a' * 24)
        self.assertEqual(body['response'], '1004')

    def test_invalid_json_and_field_shapes(self):
        for payload in ['{', '[]', 'null', '{"password": []}', '{"distribution_list": {}}']:
            with self.subTest(payload=payload):
                response = self.fetch('/out_bound', method='POST', body=payload)
                self.assertEqual(response.code, 400)
        response, _ = self.post(distribution_list=[{}])
        self.assertEqual(response.code, 400)

    def test_sms_payload_response_and_private_logs(self):
        reply = SimpleNamespace(content=b'{"status":"200","messageId":"test-id"}')
        with patch('main.requests.post', return_value=reply) as post, self.assertLogs(level='INFO') as logs:
            response, body = self.post()
        self.assertEqual(response.code, 200)
        self.assertEqual((body['result'], body['response']), ('ok', 'ok'))
        self.assertEqual((body['karaden_status'], body['karaden_message_id']), ('200', 'test-id'))
        args = post.call_args
        self.assertEqual(args.args[0], ENV['KARADEN_API_URL'])
        self.assertEqual(args.kwargs['data']['DocomoMessage'], 'private text')
        self.assertEqual(args.kwargs['data']['Token'], ENV['KARADEN_PUSH_ACCESS_KEY'])
        self.assertEqual(args.kwargs['timeout'], (5.0, 7.5))
        log = '\n'.join(logs.output)
        for private in ['private text', 'test-destination', 'test-sms-token', 'test-security-code']:
            self.assertNotIn(private, log)

    def test_fcm_legacy_branch_is_mocked(self):
        with patch('main.requests.post') as post:
            response, body = self.post(**{'class': 'F', 'distribution_list': [{'token_id': 'test-token'}]})
        self.assertEqual(response.code, 200)
        self.assertEqual(body['response'], 'ok')
        self.assertEqual(post.call_args.kwargs['json']['registration_ids'], ['test-token'])
        self.assertEqual(post.call_args.kwargs['timeout'], (5.0, 7.5))

    def test_apns_and_silent_route_dispatch(self):
        with patch.object(main.OutBoundHandler, 'sendAPNsMessage') as send:
            _, body = self.post(**{'class': 'A', 'distribution_list': [{'token_id': 'test-token'}]})
        self.assertEqual(body['response'], 'ok')
        send.assert_called_once()
        with patch('main.threading.Thread') as thread:
            _, body = self.post(**{'class': 'A', 'title': 'TO_OA_MESSAGE_SILENT', 'distribution_list': ['test-token']})
        self.assertEqual(body['response'], 'ok')
        thread.return_value.start.assert_called_once()

    def test_invalid_order_id_keeps_validation_response(self):
        response, body = self.post(mode='1', order_id='z' * 24)
        self.assertEqual(response.code, 200)
        self.assertEqual(body['response'], '1003')


class NotificationMethodTests(unittest.TestCase):
    def setUp(self):
        self.handler = object.__new__(main.OutBoundHandler)

    def test_mobile_push_method_binds_self_and_normalizes_token(self):
        client = MagicMock()
        with patch('main.new_apns_client', return_value=client):
            self.handler.executePush2('< ab cd >', 'private text', '30', 'test-order', 'default')
        client.send_message.assert_called_once()
        self.assertEqual(client.send_message.call_args.args[:2], ('abcd', 'private text'))

    def test_timeout_does_not_retry_in_sandbox(self):
        client = MagicMock()
        client.send_message.side_effect = TimeoutError()
        with patch('main.new_apns_client', return_value=client) as factory:
            self.handler.executePush2('abcd', 'text', '30', 'order', 'default')
        factory.assert_called_once_with('APP', False)
        client.send_message.assert_called_once()

    def test_explicit_environment_rejection_can_use_sandbox(self):
        production, sandbox = MagicMock(), MagicMock()
        production.send_message.side_effect = APNsError(400, 'BadDeviceToken')
        with patch('main.new_apns_client', side_effect=[production, sandbox]) as factory:
            self.handler.executePush2('abcd', 'text', '30', 'order', 'default')
        self.assertEqual(factory.call_count, 2)
        sandbox.send_message.assert_called_once()

    def test_pymongo4_count_and_insert(self):
        collection = MagicMock()
        collection.count_documents.return_value = 0
        self.handler.order_action_collection = collection
        self.handler.orderActionDataStore('30', 'test-order', 'test-number', 0, 1)
        collection.count_documents.assert_called_once_with({'order_number': 'test-number', 'order_status': '30'})
        collection.insert_one.assert_called_once()
        collection.count_documents.return_value = 1
        collection.insert_one.reset_mock()
        self.handler.orderActionDataStore('30', 'test-order', 'test-number', 0, 1)
        collection.insert_one.assert_not_called()

    def test_sms_transport_error_does_not_expose_provider_details(self):
        with patch.dict(os.environ, ENV, clear=True), patch('main.requests.post', side_effect=main.requests.ConnectionError('private-provider-detail')):
            try:
                self.handler.sendKaradenPush('test-destination', 'private-text')
            except RuntimeError:
                rendered = traceback.format_exc()
            else:
                self.fail('Expected sanitized provider error')
        self.assertNotIn('private-provider-detail', rendered)
        self.assertNotIn('test-destination', str(rendered.split('RuntimeError:')[-1]))
        self.assertIn('RuntimeError: SMS provider request failed', rendered)


if __name__ == '__main__':
    unittest.main()
