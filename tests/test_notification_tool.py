import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import notification_test_tool as tool

TOKEN1, TOKEN2 = 'aa' * 32, 'bb' * 32
DB_SETTINGS = {'MONGODB_HOSTS': '["db.example.invalid:27017"]',
               'MONGODB_USERNAME': 'synthetic-user', 'MONGODB_PASSWORD': 'synthetic-db-password',
               'MONGODB_AUTH_SOURCE': 'admin', 'MONGODB_DATABASE': 'SyntheticDB'}
SMS_SETTINGS = {'KARADEN_PUSH_ACCESS_KEY': 'synthetic-sms-key',
                'KARADEN_SECURITY_CODE': 'synthetic-security-code',
                'KARADEN_API_URL': 'https://sms.example.invalid/profile'}


class EnvironmentTests(unittest.TestCase):
    def test_quoted_environment_is_data_not_shell_and_does_not_modify_process(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config'
            path.write_text('MONGODB_HOSTS="[\\"db.example.invalid:27017\\"]"\nVALUE="$(touch /never-execute)"\n')
            path.chmod(0o600)
            before = dict(os.environ)
            values = tool.load_environment(path)
        self.assertEqual(json.loads(values['MONGODB_HOSTS']), ['db.example.invalid:27017'])
        self.assertEqual(values['VALUE'], '$(touch /never-execute)')
        self.assertEqual(dict(os.environ), before)

    def test_environment_requires_private_regular_file_and_unique_assignments(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config'; path.write_text('A=one\nA=two\n'); path.chmod(0o600)
            with self.assertRaises(tool.ToolError):
                tool.load_environment(path)
            path.write_text('A=one\n'); path.chmod(0o644)
            with self.assertRaises(tool.ToolError):
                tool.load_environment(path)
            link = Path(folder) / 'link'; link.symlink_to(path)
            with self.assertRaises(OSError):
                tool.load_environment(link)


class MerchantTests(unittest.TestCase):
    def test_loginid_exact_find_projection_limit_timeout_and_no_writes(self):
        client = MagicMock(); factory = MagicMock(return_value=client)
        collection = client['SyntheticDB']['MerchantBaseData']
        cursor = collection.find.return_value.limit.return_value
        cursor.__iter__.return_value = iter([{'apple_notif_token_array': [TOKEN1], 'sound_setting': '2'}])
        result = tool.read_merchant(DB_SETTINGS, 'synthetic-merchant', factory)
        self.assertEqual(result['sound_setting'], '2')
        collection.find.assert_called_once_with({'loginid': 'synthetic-merchant'},
                                               {'_id': 0, 'apple_notif_token_array': 1, 'sound_setting': 1},
                                               max_time_ms=3000)
        collection.find.return_value.limit.assert_called_once_with(2)
        cursor.close.assert_called_once()
        client.close.assert_called_once()
        for name in ['insert_one', 'update_one', 'delete_one', 'aggregate', 'count_documents']:
            getattr(collection, name).assert_not_called()

    def test_zero_or_duplicate_loginid_is_an_error_and_client_is_closed(self):
        for records, message in [([], 'merchant_not_found'), ([{}, {}], 'merchant_loginid_not_unique')]:
            with self.subTest(records=records):
                client = MagicMock()
                client['SyntheticDB']['MerchantBaseData'].find.return_value.limit.return_value.__iter__.return_value = iter(records)
                with self.assertRaisesRegex(tool.ToolError, message):
                    tool.read_merchant(DB_SETTINGS, 'synthetic', MagicMock(return_value=client))
                client.close.assert_called_once()

    def test_db_exception_does_not_expose_uri_or_authentication_values(self):
        factory = MagicMock(side_effect=RuntimeError('mongodb://private-user:private-password@private-host'))
        with self.assertRaises(tool.ToolError) as error:
            tool.read_merchant(DB_SETTINGS, 'synthetic', factory)
        self.assertEqual(str(error.exception), 'merchant_lookup_failed')


class APNsTests(unittest.TestCase):
    def merchant(self, tokens=None):
        return MagicMock(return_value={'apple_notif_token_array': tokens if tokens is not None else [TOKEN1, TOKEN2],
                                       'sound_setting': '2'})

    def test_preview_finds_recipient_but_never_constructs_client_or_reads_key(self):
        factory = MagicMock()
        result = tool.run_apns({}, 'synthetic-merchant', merchant_reader=self.merchant(), client_factory=factory)
        self.assertEqual(result['outcome'], 'preview')
        self.assertTrue(result['dry_run'])
        self.assertEqual(result['target_count'], 2)
        factory.assert_not_called()
        self.assertNotIn(TOKEN1, json.dumps(result))
        self.assertNotIn('synthetic-merchant', json.dumps(result))

    def test_deduplicates_tokens_uses_oa_payload_and_never_changes_business_flag(self):
        settings = {'WEBLINK_ENABLE_DELIVERY': '0'}
        reader = self.merchant(['< ' + TOKEN1.upper() + ' >', TOKEN1, '', TOKEN2])
        client = MagicMock(); client.send_message.return_value = SimpleNamespace(status=200)
        factory = MagicMock(return_value=client)
        result = tool.run_apns(settings, 'synthetic-merchant', 'synthetic APNs text', send=True,
                               merchant_reader=reader, client_factory=factory)
        self.assertEqual(settings['WEBLINK_ENABLE_DELIVERY'], '0')
        self.assertEqual(result['accepted_count'], 2)
        self.assertFalse(result['device_delivery_confirmed'])
        factory.assert_called_once_with(settings, 'production')
        self.assertEqual([c.args[0] for c in client.send_message.call_args_list], [TOKEN1, TOKEN2])
        self.assertEqual(client.send_message.call_args.kwargs,
                         {'content_available': False, 'sound': 'type12.aif', 'action_loc_key': 'msg',
                          'badge': 1, 'loc_args': ['101010101010', '']})

    def test_sandbox_is_explicit_and_does_not_automatically_fallback_or_retry(self):
        error = RuntimeError('private token and key must not appear')
        error.status, error.reason = 400, 'BadDeviceToken'
        client = MagicMock(); client.send_message.side_effect = error
        factory = MagicMock(return_value=client)
        result = tool.run_apns({}, 'synthetic', send=True, environment='sandbox',
                               merchant_reader=self.merchant([TOKEN1]), client_factory=factory)
        factory.assert_called_once_with({}, 'sandbox')
        client.send_message.assert_called_once()
        self.assertEqual(result['results'][0]['outcome'], 'rejected')
        self.assertEqual(result['results'][0]['reason'], 'BadDeviceToken')
        self.assertNotIn('private token', json.dumps(result))

    def test_partial_timeout_is_unknown_not_not_sent_and_no_secret_leaks(self):
        client = MagicMock()
        client.send_message.side_effect = [SimpleNamespace(status=200), TimeoutError('private-token-' + TOKEN2)]
        result = tool.run_apns({}, 'synthetic', send=True, merchant_reader=self.merchant(),
                               client_factory=MagicMock(return_value=client))
        self.assertEqual(result['outcome'], 'incomplete')
        self.assertEqual(result['accepted_count'], 1)
        self.assertEqual(result['results'][1]['outcome'], 'unknown')
        self.assertEqual(client.send_message.call_count, 2)
        self.assertNotIn(TOKEN2, json.dumps(result))

    def test_invalid_token_array_or_target_limit_fails_before_any_send(self):
        for tokens, maximum in [([], 100), (['not-a-token'], 100), ([TOKEN1, None], 100),
                                ([TOKEN1, TOKEN2], 1), ('not-an-array', 100)]:
            factory = MagicMock()
            with self.subTest(tokens=tokens), self.assertRaises(tool.ToolError):
                tool.run_apns({}, 'synthetic', send=True, max_targets=maximum,
                               merchant_reader=self.merchant(tokens), client_factory=factory)
            factory.assert_not_called()

    def test_parallel_large_merchant_sends_each_unique_token_once_with_bounded_workers(self):
        import threading
        import time
        from collections import Counter
        tokens = [format(n, '064x') for n in range(17)]
        lock, barrier = threading.Lock(), threading.Barrier(4)
        active = [0, 0]
        calls = []
        def send(token, *_args, **_kwargs):
            with lock:
                active[0] += 1
                active[1] = max(active)
                calls.append(token)
            try:
                if int(token, 16) < 4:
                    barrier.wait(timeout=2)
                time.sleep(.002)
                if token == tokens[5]:
                    raise TimeoutError('synthetic transport failure')
                return SimpleNamespace(status=200)
            finally:
                with lock:
                    active[0] -= 1
        client = MagicMock()
        client.send_message.side_effect = send
        result = tool.run_apns({}, 'synthetic', send=True, max_targets=1000, workers=4,
                               merchant_reader=self.merchant(tokens), client_factory=lambda *_: client)
        self.assertEqual(Counter(calls), Counter(tokens))
        self.assertEqual(active[1], 4)
        self.assertEqual(result['accepted_count'], 16)
        self.assertEqual(result['results'][5]['outcome'], 'unknown')
        self.assertEqual([x['target_index'] for x in result['results']], list(range(1, 18)))

    def test_oversized_apns_payload_fails_before_any_send(self):
        factory = MagicMock()
        with self.assertRaisesRegex(tool.ToolError, 'apns_payload_too_large'):
            tool.run_apns({}, 'synthetic', 'あ' * 1000, send=True,
                           merchant_reader=self.merchant(), client_factory=factory)
        factory.assert_not_called()


class SMSTests(unittest.TestCase):
    def session(self, body=None, status=200):
        response = MagicMock()
        response.status_code = status
        response.iter_content.return_value = [json.dumps(body if body is not None else {'status': '100', 'messageId': 'synthetic-message-id'}).encode()]
        session = MagicMock()
        session.post.return_value.__enter__.return_value = response
        factory = MagicMock()
        factory.return_value.__enter__.return_value = session
        return factory, session, response

    def test_domestic_number_normalization_and_bad_inputs(self):
        self.assertEqual(tool.domestic_phone('+81 90-1234-5678'), '09012345678')
        self.assertEqual(tool.domestic_phone('０９０－１２３４－５６７８'), '09012345678')
        for value in ['123', '+1-555-0000', '090abc45678', '09012345678;id']:
            with self.assertRaises(tool.ToolError):
                tool.domestic_phone(value)

    def test_preview_never_calls_network_and_masks_phone(self):
        factory = MagicMock()
        result = tool.run_sms({}, '09012345678', 'synthetic-private-text', session_factory=factory)
        factory.assert_not_called()
        self.assertEqual(result['outcome'], 'preview')
        self.assertNotIn('09012345678', json.dumps(result))
        self.assertNotIn('synthetic-private-text', json.dumps(result))

    def test_sms_exact_form_fields_verified_tls_no_redirect_and_one_request(self):
        factory, session, response = self.session()
        result = tool.run_sms(SMS_SETTINGS, '090-1234-5678', 'synthetic-private-text', send=True, session_factory=factory)
        self.assertEqual(result['outcome'], 'accepted')
        self.assertFalse(result['device_delivery_confirmed'])
        self.assertEqual(result['karaden_status'], '100')
        self.assertEqual(result['karaden_message_id'], 'synthetic-message-id')
        session.post.assert_called_once()
        args = session.post.call_args
        self.assertEqual(args.args, (SMS_SETTINGS['KARADEN_API_URL'],))
        self.assertEqual(args.kwargs['data'],
                         {'Token': 'synthetic-sms-key', 'SecurityCode': 'synthetic-security-code',
                          'To': '09012345678', **{name: 'synthetic-private-text' for name in tool.SMS_TEXT_FIELDS}})
        self.assertEqual(args.kwargs['timeout'], (5.0, 7.5))
        self.assertFalse(args.kwargs['allow_redirects'])
        self.assertTrue(args.kwargs['verify'])
        self.assertFalse(session.trust_env)
        for private in ['synthetic-sms-key', 'synthetic-security-code', '09012345678', 'synthetic-private-text']:
            self.assertNotIn(private, json.dumps(result))

    def test_karaden_authentication_failure_is_rejected_even_when_http_is_200(self):
        factory, session, _ = self.session({'status': '201'})
        result = tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
        self.assertEqual(result['http_status'], 200)
        self.assertEqual(result['outcome'], 'rejected')
        self.assertFalse(result['provider_accepted'])
        self.assertEqual(result['error'], 'karaden_authentication_failed')
        self.assertIsNone(result['karaden_message_id'])
        session.post.assert_called_once()

    def test_karaden_body_status_has_its_own_success_and_failure_codes(self):
        for body, outcome in [({'status': '100', 'messageId': 'synthetic-id'}, 'accepted'),
                              ({'status': 202}, 'rejected'), ({'status': '999'}, 'rejected'),
                              ({'status': '200'}, 'unknown'), ({'status': '2010'}, 'unknown'),
                              ({'status': 'success'}, 'unknown')]:
            with self.subTest(body=body):
                factory, session, _ = self.session(body)
                result = tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
                self.assertEqual(result['outcome'], outcome)
                session.post.assert_called_once()

    def test_transport_timeout_is_unknown_no_retry_and_hides_exception(self):
        factory, session, response = self.session()
        session.post.side_effect = TimeoutError('private-phone-09012345678 private key')
        result = tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
        self.assertEqual(result['outcome'], 'unknown')
        session.post.assert_called_once()
        self.assertNotIn('private-phone', json.dumps(result))

    def test_response_size_invalid_json_and_unsuccessful_http(self):
        for body, status, outcome in [({'status': '200'}, 500, 'http_error'), ([], 200, 'unknown')]:
            factory, _, _ = self.session(body, status)
            result = tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
            self.assertEqual(result['outcome'], outcome)
        factory, _, response = self.session()
        response.iter_content.return_value = [b'x' * 65537]
        self.assertEqual(tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True,
                                     session_factory=factory)['error'], 'provider_response_too_large')
        factory, _, response = self.session()
        response.iter_content.return_value = [b'not-json private-body']
        result = tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
        self.assertEqual(result['error'], 'invalid_provider_response')
        self.assertNotIn('private-body', json.dumps(result))

    def test_insecure_endpoint_and_empty_text_are_refused_before_network(self):
        factory = MagicMock()
        for endpoint in ['http://example.invalid', 'https://user:private-password@example.invalid']:
            with self.assertRaises(tool.ToolError):
                tool.run_sms(SMS_SETTINGS | {'KARADEN_API_URL': endpoint}, '09012345678', 'synthetic', send=True, session_factory=factory)
        with self.assertRaises(tool.ToolError):
            tool.run_sms(SMS_SETTINGS, '09012345678', '  ', send=True, session_factory=factory)
        factory.assert_not_called()


class CLITests(unittest.TestCase):
    def test_preview_and_send_flag_are_explicit_and_json_time_is_jst(self):
        for flags, send in [([], False), (['--send'], True)]:
            with patch('notification_test_tool.run_apns', return_value={'outcome': 'preview'}) as run, contextlib.redirect_stdout(io.StringIO()) as output:
                code = tool.main(['apns', '--loginid', 'synthetic', *flags])
            self.assertEqual(code, 0)
            self.assertEqual(run.call_args.kwargs['send'], send)
            self.assertTrue(json.loads(output.getvalue())['process_date'].endswith('+09:00'))

    def test_sms_text_file_preserves_content_and_is_not_printed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'message'; path.write_text('synthetic private body\n', encoding='utf-8')
            with patch('notification_test_tool.run_sms', return_value={'outcome':'preview'}) as run, contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(tool.main(['sms','--phone','09012345678','--text-file',str(path)]),0)
            self.assertEqual(run.call_args.args[2], 'synthetic private body\n')
            self.assertNotIn('synthetic private body', output.getvalue())

    def test_errors_do_not_echo_raw_input_or_provider_messages(self):
        with patch('notification_test_tool.run_apns', side_effect=RuntimeError('private-uri-and-token')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(tool.main(['apns','--loginid','synthetic']),1)
        self.assertNotIn('private-uri-and-token', output.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit):
                tool.main(['sms','--unsupported','private-body-09012345678'])
        self.assertNotIn('private-body-09012345678', error.getvalue())


if __name__ == '__main__':
    unittest.main()
