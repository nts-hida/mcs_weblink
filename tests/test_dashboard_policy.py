import asyncio
import datetime as dt
import json
import os
import threading
import unittest
from unittest.mock import MagicMock, patch

from bson import ObjectId
from pymongo.errors import ServerSelectionTimeoutError

from dashboard_core import (BoundedWorkers, CollectionPolicy, Config, DatabaseReader,
                            DashboardError, bounded_int, equal_filter, safe_value)


def config(**changes):
    values = dict(cookie_secret='synthetic-cookie-value-0123456789abcdef',
                  mongodb_uri='mongodb://example.invalid', databases=frozenset({'Approved'}),
                  collections=frozenset({('Approved', 'OrderData'), ('Approved', 'OrderActionData')}),
                  policies={('Approved', 'OrderData'): CollectionPolicy(
                      ('_id', 'order_number', 'record_date', 'order_status'), ('_id', 'order_number'), 'record_date', 'record_date_-1__id_-1'),
                      ('Approved', 'OrderActionData'): CollectionPolicy(
                          ('_id', 'record_id', 'record_date', 'link_flg'), ('record_id',), 'record_date', 'record_date_-1__id_-1')})
    return Config(**(values | changes))


class PolicyTests(unittest.TestCase):
    def test_fail_closed_defaults_and_repr(self):
        value = Config(cookie_secret='x' * 40, mongodb_uri='mongodb://synthetic-private-uri')
        self.assertFalse(value.database_enabled)
        self.assertNotIn('synthetic-private-uri', repr(value))
        self.assertNotIn('x' * 40, repr(value))
        self.assertFalse(Config(cookie_secret='x' * 40).database_enabled)

    def test_empty_collection_or_policy_never_means_all(self):
        for changes in [{'collections': frozenset(), 'policies': {}}, {'policies': {}}]:
            reader = DatabaseReader(config(**changes))
            self.assertEqual(reader.metadata(), {'enabled': False, 'date_mode': 'unconfirmed', 'databases': []})
            with self.assertRaises(DashboardError):
                reader.documents('Approved', 'OrderData')

    def test_no_wildcards_or_person_data(self):
        for coll in ['*', 'PersonData', 'PushMessageData']:
            with self.assertRaises(DashboardError):
                config(collections=frozenset({('Approved', coll)}), policies={})

    def test_no_pii_fields_or_unknown_index(self):
        for fields, index in [(('_id', 'phone'), '_id_'), (('_id',), '')]:
            with self.assertRaises(DashboardError):
                config(policies={('Approved', 'OrderData'): CollectionPolicy(fields, ('_id',), '_id', index)})

    def test_operator_nested_list_and_unknown_filter_rejected(self):
        for query in [{'$where': 'x'}, {'_id': {'$gt': 1}}, {'order_number': [1]},
                      {'a.b': 1}, {'token': 'x'}, {'order_number': float('nan')},
                      {'_id': 'invalid'}, {'order_number': 'x' * 257}]:
            with self.subTest(query=query), self.assertRaises(DashboardError):
                equal_filter(query, {'_id', 'order_number'})
        result = equal_filter({'_id': 'a' * 24, 'order_number': 10}, {'_id', 'order_number'})
        self.assertIsInstance(result['_id'], ObjectId)
        self.assertEqual(result['order_number'], 10)

    def test_response_masking_and_timezone(self):
        value = safe_value({'password': 'synthetic-password', 'a': {'token': 'synthetic-token'},
                            'name': '山田太郎', 'address': '東京都新宿区', 'body': '通知本文',
                            'phone': '090-1234-5678', 'order_number': '09012345678',
                            'misc': '<script>alert(1)</script>', 'time': dt.datetime(2026, 1, 1),
                            '_id': ObjectId('a' * 24)}, date_mode='jst_wall_clock')
        result = json.dumps(value, ensure_ascii=False)
        for private in ['synthetic-password', 'synthetic-token', '山田太郎', '東京都', '通知本文', '09012345678', '<script>']:
            self.assertNotIn(private, result)
        self.assertTrue(value['time'].endswith('+09:00'))

    def test_db_dates_do_not_apply_an_unconfirmed_nine_hour_shift(self):
        value = dt.datetime(2026, 12, 8, 14, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(safe_value(value), '[日時基準未確認]')
        self.assertEqual(safe_value(value, date_mode='jst_wall_clock'), '2026-12-08T14:00:00+09:00')
        self.assertEqual(safe_value(value, date_mode='utc_instant'), '2026-12-08T23:00:00+09:00')
        from dashboard_core import now
        self.assertTrue(now().endswith('+09:00'))

    def test_origin_and_config_safety(self):
        for origin in ['http://example.invalid', 'https://example.invalid/path', 'https://user:pass@example.invalid', 'file:///tmp/a']:
            with self.assertRaises(DashboardError):
                config(origin=origin)
        config(origin='https://ops.example.invalid')
        for setting in [{'WEBLINK_DASHBOARD_CONTROL_ENABLED': 'true'}, {'WEBLINK_DASHBOARD_PEERS': '{}'},
                        {'WEBLINK_DASHBOARD_ALLOWED_COLLECTIONS': 'Approved.*'}]:
            with patch.dict(os.environ, {'WEBLINK_DASHBOARD_COOKIE_SECRET': 'x' * 40} | setting, clear=True):
                with self.assertRaises(DashboardError):
                    Config.from_env()

    def test_limit_never_allows_boolean_or_over_100(self):
        for limit in [0, 101, True, -1, '10000000', 'abc']:
            with self.assertRaises(DashboardError):
                bounded_int(limit)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.factory = MagicMock(return_value=self.client)
        self.reader = DatabaseReader(config(), self.factory)
        self.collection = self.client['Approved']['OrderData']
        self.cursor = MagicMock()
        self.collection.find.return_value.sort.return_value.hint.return_value.limit.return_value = self.cursor

    def test_fixed_projection_sort_index_and_limits(self):
        self.cursor.__iter__.return_value = iter([{'_id': ObjectId('a' * 24), 'order_number': 12,
                                                  'token': 'not-in-projection', 'phone': '09012345678'}] * 31)
        result = self.reader.documents('Approved', 'OrderData', {}, 30)
        self.assertEqual(result['retrieved_count'], 30)
        self.assertTrue(result['truncated'])
        self.assertNotIn('token', json.dumps(result))
        self.collection.find.assert_called_once()
        self.assertEqual(self.collection.find.call_args.kwargs['max_time_ms'], 3000)
        self.collection.find.return_value.sort.assert_called_once_with([('record_date', -1), ('_id', -1)])
        self.collection.find.return_value.sort.return_value.hint.assert_called_once_with('record_date_-1__id_-1')
        self.cursor.close.assert_called_once()
        self.factory.assert_called_once()
        for name in ['count_documents', 'estimated_document_count', 'aggregate', 'insert_one', 'update_one', 'delete_one']:
            getattr(self.collection, name).assert_not_called()

    def test_unapproved_collection_never_creates_client(self):
        with self.assertRaises(DashboardError):
            self.reader.documents('Other', 'OrderData')
        self.factory.assert_not_called()

    def test_private_driver_errors_are_not_returned(self):
        self.collection.find.side_effect = ServerSelectionTimeoutError('mongodb://private-user:private-value@host')
        with self.assertRaises(DashboardError) as error:
            self.reader.documents('Approved', 'OrderData')
        self.assertEqual(error.exception.code, 'database_query_failed')
        self.assertNotIn('private-value', str(error.exception))

    def test_ping_is_cached_and_distinguishes_business_credentials(self):
        self.client.admin.command.return_value = {'ok': 1}
        result = self.reader.status()
        self.assertEqual(result['state'], 'connected')
        self.assertFalse(result['business_account_verified'])
        self.assertTrue(self.reader.status()['cached'])
        self.client.admin.command.assert_called_once_with('ping')

    def test_orders_are_unavailable_without_schema_confirmation(self):
        with self.assertRaises(DashboardError) as error:
            self.reader.orders()
        self.assertEqual(error.exception.code, 'order_schema_not_confirmed')
        self.factory.assert_not_called()

    def test_order_detail_uses_fixed_filters_and_never_claims_delivery(self):
        reader = DatabaseReader(config(order_database='Approved', order_schema_confirmed=True, db_date_mode='jst_wall_clock'))
        with patch.object(reader, 'documents', side_effect=[{'documents': [{'_id': 'a' * 24}]}, {'documents': [{'link_flg': 1}], 'truncated': False}]) as find:
            result = reader.orders(identifier='a' * 24)
        self.assertEqual(result['notification_evidence'], 'unknown')
        self.assertEqual(find.call_args_list[1].args, ('Approved', 'OrderActionData', {'record_id': 'a' * 24}, 100))


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_db_pool_does_not_block_os_pool_and_timed_out_slot_stays_full(self):
        db, system = BoundedWorkers(1), BoundedWorkers(1)
        release = threading.Event()
        try:
            pending = asyncio.create_task(db.run(release.wait, timeout=.02))
            await asyncio.sleep(.005)
            with self.assertRaises(DashboardError) as busy:
                await db.run(lambda: 1)
            self.assertEqual(busy.exception.code, 'reader_busy')
            self.assertEqual(await system.run(lambda: 'available'), 'available')
            with self.assertRaises(DashboardError) as timeout:
                await pending
            self.assertEqual(timeout.exception.code, 'reader_timeout')
            with self.assertRaises(DashboardError):
                await db.run(lambda: 1)
        finally:
            release.set()
            await asyncio.sleep(.02)
            db.close()
            system.close()
