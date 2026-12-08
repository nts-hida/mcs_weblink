import os
import unittest
from unittest.mock import MagicMock, patch

import runtime_config


class RuntimeTests(unittest.TestCase):
    def test_configuration_error_names_only(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'WEBLINK_INBOUND_ID'):
                runtime_config.validate_configuration()

    def test_delivery_requires_explicit_opt_in(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(runtime_config.delivery_enabled())
            with patch('runtime_config.APNsClient') as client:
                with self.assertRaises(RuntimeError):
                    runtime_config.new_apns_client('APP', False)
            client.assert_not_called()

    def test_database_settings_and_deferred_connect(self):
        values = {'MONGODB_HOSTS': '["db.example.invalid:27017"]',
                  'MONGODB_USERNAME': 'test-user', 'MONGODB_PASSWORD': 'test-password',
                  'MONGODB_AUTH_SOURCE': 'admin', 'MONGODB_DATABASE': 'test-db'}
        with patch.dict(os.environ, values, clear=True), patch('runtime_config.MongoClient') as client:
            runtime_config.new_database()
        client.assert_called_once()
        self.assertFalse(client.call_args.kwargs['connect'])
        self.assertEqual(client.call_args.kwargs['socketTimeoutMS'], 10000)


if __name__ == '__main__':
    unittest.main()
