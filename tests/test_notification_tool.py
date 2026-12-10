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
import scripts.dashboard_notification_request as gateway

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

    def test_preview_deduplicates_targets_and_does_not_change_delivery_flag(self):
        settings = {'WEBLINK_ENABLE_DELIVERY': '0'}
        result = tool.run_apns(settings, 'synthetic', merchant_reader=self.merchant(['< '+TOKEN1.upper()+' >', TOKEN1, '', TOKEN2]))
        self.assertEqual(result['target_count'], 2)
        self.assertEqual(settings['WEBLINK_ENABLE_DELIVERY'], '0')

    def test_direct_apns_delivery_is_removed(self):
        reader = self.merchant()
        with self.assertRaisesRegex(tool.ToolError, 'use_out_bound_for_delivery'):
            tool.run_apns({}, 'synthetic', send=True, merchant_reader=reader)
        reader.assert_not_called()

    def test_invalid_token_array_or_target_limit_fails_before_any_send(self):
        for tokens, maximum in [([], 100), (['not-a-token'], 100), ([TOKEN1, None], 100),
                                ([TOKEN1, TOKEN2], 1), ('not-an-array', 100)]:
            factory = MagicMock()
            with self.subTest(tokens=tokens), self.assertRaises(tool.ToolError):
                tool.run_apns({}, 'synthetic', max_targets=maximum,
                               merchant_reader=self.merchant(tokens), client_factory=factory)
            factory.assert_not_called()

    def test_oversized_apns_payload_fails_before_any_send(self):
        factory = MagicMock()
        with self.assertRaisesRegex(tool.ToolError, 'apns_payload_too_large'):
            tool.run_apns({}, 'synthetic', 'あ' * 1000,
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

    def test_direct_sms_delivery_is_removed(self):
        factory = MagicMock()
        with self.assertRaisesRegex(tool.ToolError, 'use_out_bound_for_delivery'):
            tool.run_sms(SMS_SETTINGS, '09012345678', 'synthetic', send=True, session_factory=factory)
        factory.assert_not_called()

    def test_karaden_authentication_failure_is_rejected_even_when_http_is_200(self):
        result = tool.apply_karaden_response({}, 200, '201', None)
        self.assertEqual(result['outcome'], 'rejected')
        self.assertFalse(result['provider_accepted'])
        self.assertEqual(result['error'], 'karaden_authentication_failed')
        self.assertIsNone(result['karaden_message_id'])

    def test_karaden_body_status_has_its_own_success_and_failure_codes(self):
        for code, outcome in [('100', 'accepted'), (202, 'rejected'), ('999', 'rejected'),
                               ('200', 'unknown'), ('2010', 'unknown'), ('success', 'unknown')]:
            with self.subTest(code=code):
                result = tool.apply_karaden_response({}, 200, code, 'synthetic-id')
                self.assertEqual(result['outcome'], outcome)
        self.assertEqual(tool.apply_karaden_response({}, 500, '100', 'synthetic-id')['outcome'], 'http_error')


class CLITests(unittest.TestCase):
    def test_preview_and_send_flag_are_explicit_and_json_time_is_jst(self):
        for flags, send in [([], False), (['--send'], True)]:
            def execute(payload, _settings):
                return {'outcome': 'submitted' if payload['action'] == 'send' else 'preview',
                        '_snapshot': 'synthetic', 'target_count': 1}
            with patch.object(gateway, 'execute', side_effect=execute) as run, contextlib.redirect_stdout(io.StringIO()) as output:
                code = tool.main(['apns', '--loginid', 'synthetic', *flags])
            self.assertEqual(code, 0)
            self.assertEqual(run.call_count, 2 if send else 1)
            self.assertEqual(run.call_args.args[0]['action'], 'send' if send else 'preview')
            self.assertTrue(json.loads(output.getvalue())['process_date'].endswith('+09:00'))

    def test_sms_text_file_preserves_content_and_is_not_printed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'message'; path.write_text('synthetic private body\n', encoding='utf-8')
            with patch.object(gateway, 'execute', return_value={'outcome':'preview'}) as run, contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(tool.main(['sms','--phone','09012345678','--text-file',str(path)]),0)
            self.assertEqual(run.call_args.args[0]['text'], 'synthetic private body\n')
            self.assertNotIn('synthetic private body', output.getvalue())

    def test_errors_do_not_echo_raw_input_or_provider_messages(self):
        with patch.object(gateway, 'execute', side_effect=RuntimeError('private-uri-and-token')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(tool.main(['apns','--loginid','synthetic']),1)
        self.assertNotIn('private-uri-and-token', output.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit):
                tool.main(['sms','--unsupported','private-body-09012345678'])
        self.assertNotIn('private-body-09012345678', error.getvalue())


if __name__ == '__main__':
    unittest.main()
