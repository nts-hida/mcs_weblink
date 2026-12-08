import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from apns_client import APNsClient, APNsError


class APNsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.key = ec.generate_private_key(ec.SECP256R1())
        path = Path(self.directory.name) / 'test-key.p8'
        path.write_bytes(self.key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        self.client = APNsClient('TESTTEAM', 'com.example.test', 'TESTKEY', str(path))

    def response(self, status=200, reason='Success', version=b'HTTP/2'):
        return httpx.Response(status, json={'reason': reason}, extensions={'http_version': version})

    def test_alert_payload_and_real_es256_signature(self):
        transport = MagicMock()
        transport.__enter__.return_value.post.return_value = self.response()
        with patch('apns_client.httpx.Client', return_value=transport) as client:
            response = self.client.send_message('a' * 64, 'test text', badge=1, sound='default',
                                                action_loc_key='PUSH', loc_key='test text',
                                                loc_args=['30', 'test text', 'test-order'])
        self.assertEqual(response.status, 200)
        self.assertTrue(client.call_args.kwargs['http2'])
        self.assertTrue(client.call_args.kwargs['verify'])
        args = transport.__enter__.return_value.post.call_args
        self.assertEqual(args.args[0], 'https://api.push.apple.com/3/device/' + 'a' * 64)
        payload = json.loads(args.kwargs['content'])
        self.assertEqual(payload, {'aps': {'alert': {'body': 'test text', 'action-loc-key': 'PUSH',
                                                   'loc-key': 'test text',
                                                   'loc-args': ['30', 'test text', 'test-order']},
                                         'badge': 1, 'sound': 'default'}})
        headers = args.kwargs['headers']
        claims = jwt.decode(headers['authorization'].split()[1], self.key.public_key(), algorithms=['ES256'])
        self.assertEqual(claims['iss'], 'TESTTEAM')
        self.assertEqual(headers['apns-push-type'], 'alert')
        self.assertEqual(headers['apns-priority'], '10')
        transport.__exit__.assert_called_once()

    def test_background_headers(self):
        with patch('apns_client.httpx.Client') as transport:
            transport.return_value.__enter__.return_value.post.return_value = self.response()
            self.client.send_message('abcd', None, content_available=True, badge=0)
        kwargs = transport.return_value.__enter__.return_value.post.call_args.kwargs
        self.assertEqual(kwargs['headers']['apns-push-type'], 'background')
        self.assertEqual(kwargs['headers']['apns-priority'], '5')
        self.assertEqual(json.loads(kwargs['content'])['aps']['content-available'], 1)

    def test_provider_errors_exclude_device_and_body(self):
        with patch('apns_client.httpx.Client') as transport:
            transport.return_value.__enter__.return_value.post.return_value = self.response(400, 'BadDeviceToken')
            with self.assertRaises(APNsError) as raised:
                self.client.send_message('a' * 64, 'private text')
        self.assertEqual(raised.exception.reason, 'BadDeviceToken')
        self.assertNotIn('a' * 64, str(raised.exception))
        self.assertNotIn('private text', str(raised.exception))

    def test_http1_is_rejected(self):
        with patch('apns_client.httpx.Client') as transport:
            transport.return_value.__enter__.return_value.post.return_value = self.response(version=b'HTTP/1.1')
            with self.assertRaises(RuntimeError):
                self.client.send_message('abcd', 'text')

    def test_payload_limit_and_invalid_token_fail_before_network(self):
        with patch('apns_client.httpx.Client') as transport:
            with self.assertRaises(ValueError):
                self.client.send_message('not/a/token', 'text')
            with self.assertRaises(ValueError):
                self.client.send_message('abcd', 'x' * 5000)
        transport.assert_not_called()


if __name__ == '__main__':
    unittest.main()
