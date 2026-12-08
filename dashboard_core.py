"""Read-only dashboard policy, bounded workers and approved MongoDB projections."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import datetime as dt
import ipaddress
import json
import math
import os
import re
import threading
import time
from urllib.parse import urlsplit

from bson import ObjectId
from pymongo import MongoClient
from pymongo.errors import PyMongoError

UNITS = {
    'weblink': 'weblink.service', 'nginx': 'nginx.service',
    'crond': 'crond.service', 'dashboard': 'weblink-ops-dashboard.service',
}
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_DOCUMENTS = 100
JST = dt.timezone(dt.timedelta(hours=9), 'JST')
SAFE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}\Z')
PRIVATE_FIELD = re.compile(
    r'pass|secret|token|credential|authorization|private.?key|api.?key|'
    r'tel|phone|mobile|address|email|name|body|message|device|氏名|住所|電話|本文', re.I)
# Displayable columns are deliberately narrow, even if a configuration mistakenly
# names a field containing personal information. Live schema/index approval is
# still required before collection policy or the orders view can be enabled.
SAFE_FIELDS = {
    'OrderData': {'_id', 'order_number', 'record_date', 'order_status', 'target_record_id'},
    'OrderActionData': {'_id', 'record_date', 'order_number', 'order_status', 'record_id',
                        'furikae_flg', '_state_flg', 'link_flg'},
    'MerchantBaseData': {'_id', 'merchant_code'},
}


class DashboardError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def now():
    return dt.datetime.now(JST).isoformat()


def bounded_int(value, default=30, maximum=100):
    if value is None:
        return default
    if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,4}', str(value)):
        raise DashboardError('invalid_limit')
    number = int(value)
    if not 1 <= number <= maximum:
        raise DashboardError('invalid_limit')
    return number


def safe_value(value, depth=0, budget=None, date_mode='unconfirmed'):
    """Never serialize unapproved fields, arbitrary objects, binary or free text."""
    if budget is None:
        budget = [200]
    budget[0] -= 1
    if depth > 5 or budget[0] < 0:
        return '[非表示]'
    if isinstance(value, dict):
        return {str(k)[:64]: '[非表示]' if PRIVATE_FIELD.search(str(k)) else safe_value(v, depth + 1, budget, date_mode)
                for k, v in list(value.items())[:30]}
    if isinstance(value, (list, tuple)):
        return [safe_value(v, depth + 1, budget, date_mode) for v in value[:100]]
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dt.datetime):
        if date_mode == 'unconfirmed':
            return '[日時基準未確認]'
        if date_mode == 'jst_wall_clock':
            # Legacy naive datetime.now() values may have been encoded by
            # PyMongo as UTC while retaining the JST wall-clock numbers.
            value = value.replace(tzinfo=JST)
        elif date_mode == 'utc_instant':
            if value.tzinfo is None:
                value = value.replace(tzinfo=dt.timezone.utc)
            value = value.astimezone(JST)
        else:
            return '[日時基準未確認]'
        return value.isoformat()
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        # Safe identifiers and ISO dates only; free text and phone-like values
        # are not needed for this first, privacy-preserving operations view.
        if re.fullmatch(r'[a-fA-F0-9]{24}', value):
            return value
        if re.search(r'(?:\+?81[- ]?|0)\d{1,4}[- ]?\d{1,4}[- ]?\d{4}', value):
            return '[非表示]'
        if len(value) <= 64 and re.fullmatch(r'[A-Za-z0-9_.:/+\- ]{0,64}', value):
            return value
    return '[非表示]'


def equal_filter(query, fields):
    if not isinstance(query, dict) or len(query) > 8:
        raise DashboardError('invalid_filter')
    output = {}
    for key, value in query.items():
        if key not in fields or not SAFE_NAME.fullmatch(key) or key.startswith('$'):
            raise DashboardError('field_not_allowed')
        if isinstance(value, (dict, list, tuple)) or not isinstance(value, (str, bool, int, float, type(None))):
            raise DashboardError('only_scalar_equality_allowed')
        if isinstance(value, str) and (len(value) > 256 or '\x00' in value):
            raise DashboardError('invalid_filter_value')
        if isinstance(value, float) and not math.isfinite(value):
            raise DashboardError('invalid_filter_value')
        if key == '_id':
            if not isinstance(value, str) or not ObjectId.is_valid(value):
                raise DashboardError('invalid_object_id')
            value = ObjectId(value)
        output[key] = value
    return output


@dataclass(frozen=True)
class CollectionPolicy:
    fields: tuple
    query_fields: tuple
    sort: str
    index: str


@dataclass
class Config:
    cookie_secret: str = field(repr=False)
    origin: str = 'http://127.0.0.1:18080'
    node_id: str = 'weblink11'
    node_label: str = 'WEBLINK_11'
    mongodb_uri: str = field(default='', repr=False)
    databases: frozenset = frozenset()
    collections: frozenset = frozenset()
    policies: dict = field(default_factory=dict)
    order_database: str = ''
    order_schema_confirmed: bool = False
    db_date_mode: str = 'unconfirmed'

    def __post_init__(self):
        if self.db_date_mode not in {'unconfirmed', 'jst_wall_clock', 'utc_instant'}:
            raise DashboardError('invalid_database_date_mode')
        if len(self.cookie_secret) < 32:
            raise DashboardError('cookie_secret_required')
        if self.node_id != 'weblink11' or self.node_label != 'WEBLINK_11':
            raise DashboardError('unexpected_node_identity')
        parsed = urlsplit(self.origin)
        try:
            parsed.port
        except ValueError:
            raise DashboardError('invalid_public_origin') from None
        if parsed.scheme not in {'https', 'http'} or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise DashboardError('invalid_public_origin')
        if parsed.scheme == 'http':
            try:
                loopback = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise DashboardError('http_origin_must_be_loopback')
        if any(not SAFE_NAME.fullmatch(db) for db in self.databases):
            raise DashboardError('invalid_database_allowlist')
        if any(db not in self.databases or coll not in SAFE_FIELDS for db, coll in self.collections):
            raise DashboardError('invalid_collection_allowlist')
        for pair, policy in self.policies.items():
            if pair not in self.collections or not isinstance(policy, CollectionPolicy):
                raise DashboardError('invalid_collection_policy')
            allowed = SAFE_FIELDS[pair[1]]
            if (not policy.fields or not set(policy.fields) <= allowed or
                    not set(policy.query_fields) <= set(policy.fields) or
                    policy.sort not in policy.fields or not policy.index or len(policy.index) > 128 or
                    not re.fullmatch(r'[A-Za-z0-9_.-]+', policy.index)):
                raise DashboardError('invalid_collection_policy')

    @classmethod
    def from_env(cls):
        env = os.environ
        # No controls or peers are implemented. Configuration must not imply
        # that either feature becomes available just by setting a variable.
        if env.get('WEBLINK_DASHBOARD_CONTROL_ENABLED', 'false') != 'false':
            raise DashboardError('controls_are_not_supported')
        if env.get('WEBLINK_DASHBOARD_PEERS', '') or env.get('WEBLINK_DASHBOARD_ALLOW_INSECURE_PEERS', 'false') != 'false':
            raise DashboardError('peers_are_not_supported')
        databases = frozenset(x.strip() for x in env.get('WEBLINK_DASHBOARD_ALLOWED_DATABASES', '').split(',') if x.strip())
        pairs = set()
        for item in env.get('WEBLINK_DASHBOARD_ALLOWED_COLLECTIONS', '').split(','):
            if not item.strip():
                continue
            parts = item.strip().split('.')
            if len(parts) != 2 or '*' in item:
                raise DashboardError('invalid_collection_allowlist')
            pairs.add(tuple(parts))
        try:
            raw = json.loads(env.get('WEBLINK_DASHBOARD_COLLECTION_POLICY_JSON', '{}'))
            if not isinstance(raw, dict):
                raise ValueError()
            policies = {tuple(k.split('.')): CollectionPolicy(tuple(v['fields']), tuple(v['query_fields']), v['sort'], v['index'])
                        for k, v in raw.items()}
        except (ValueError, TypeError, KeyError, AttributeError):
            raise DashboardError('invalid_collection_policy') from None
        return cls(
            cookie_secret=env.get('WEBLINK_DASHBOARD_COOKIE_SECRET', ''),
            origin=env.get('WEBLINK_DASHBOARD_PUBLIC_ORIGIN', 'http://127.0.0.1:18080'),
            node_id=env.get('WEBLINK_DASHBOARD_NODE_ID', 'weblink11'),
            node_label=env.get('WEBLINK_DASHBOARD_NODE_LABEL', 'WEBLINK_11'),
            mongodb_uri=env.get('WEBLINK_DASHBOARD_MONGODB_URI', ''),
            databases=databases, collections=frozenset(pairs), policies=policies,
            order_database=env.get('WEBLINK_DASHBOARD_ORDER_DATABASE', ''),
            order_schema_confirmed=env.get('WEBLINK_DASHBOARD_ORDER_SCHEMA_CONFIRMED', 'false') == 'true',
            db_date_mode=env.get('WEBLINK_DASHBOARD_DB_DATE_MODE', 'unconfirmed'),
        )

    @property
    def database_enabled(self):
        return bool(self.mongodb_uri and self.databases and self.collections and self.policies)


class BoundedWorkers:
    """No unbounded executor queue. Timeouts keep slots occupied until work ends."""
    def __init__(self, workers):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='ops-read')
        self.lock = threading.Lock()
        self.inflight = 0
        self.capacity = workers

    async def run(self, function, *args, timeout=9):
        with self.lock:
            if self.inflight >= self.capacity:
                raise DashboardError('reader_busy', 503)
            self.inflight += 1
        try:
            future = self.executor.submit(function, *args)
        except Exception:
            self.release(None)
            raise
        future.add_done_callback(self.release)
        try:
            wrapped = asyncio.wrap_future(future)
            wrapped.add_done_callback(lambda item: item.exception() if not item.cancelled() else None)
            return await asyncio.wait_for(asyncio.shield(wrapped), timeout)
        except asyncio.TimeoutError:
            raise DashboardError('reader_timeout', 503) from None

    def release(self, _):
        with self.lock:
            self.inflight -= 1

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)


class DatabaseReader:
    def __init__(self, config, client_factory=MongoClient):
        self.config, self.factory = config, client_factory
        self._client = None
        self._lock = threading.Lock()
        self._status = None

    def client(self):
        with self._lock:
            if self._client is None:
                self._client = self.factory(
                    self.config.mongodb_uri, connect=False, serverSelectionTimeoutMS=3000,
                    connectTimeoutMS=3000, socketTimeoutMS=5000, maxPoolSize=2,
                    waitQueueTimeoutMS=1000, tz_aware=True,
                )
            return self._client

    def status(self):
        if not self.config.mongodb_uri:
            return {'state': 'not_configured', 'checked_at': now()}
        # Short cache, including failures, prevents repeated polling of a bad DB.
        with self._lock:
            cached = self._status
        if cached and time.monotonic() - cached[0] < 30:
            return dict(cached[1], cached=True)
        start = time.monotonic()
        try:
            success = self.client().admin.command('ping').get('ok') == 1
            result = {'state': 'connected' if success else 'unavailable',
                      'latency_ms': round((time.monotonic() - start) * 1000),
                      'checked_at': now(), 'account': 'dashboard_only',
                      'business_account_verified': False}
        except (PyMongoError, ValueError):
            result = {'state': 'unavailable', 'checked_at': now(), 'error': 'database_unavailable'}
        with self._lock:
            self._status = time.monotonic(), result
        return dict(result, cached=False)

    def metadata(self):
        return {'enabled': self.config.database_enabled, 'date_mode': self.config.db_date_mode, 'databases': [
            {'database': db, 'collections': [
                {'collection': coll, 'fields': list(policy.fields), 'query_fields': list(policy.query_fields)}
                for (database, coll), policy in sorted(self.config.policies.items()) if database == db]}
            for db in sorted(self.config.databases)] if self.config.database_enabled else []}

    def documents(self, db, collection, query=None, limit=30):
        pair = (db, collection)
        if not self.config.database_enabled:
            raise DashboardError('database_not_configured', 503)
        if pair not in self.config.collections or pair not in self.config.policies:
            raise DashboardError('collection_not_allowed', 403)
        policy = self.config.policies[pair]
        query = equal_filter({} if query is None else query, policy.query_fields)
        limit = bounded_int(limit)
        documents, truncated, size = [], False, 0
        try:
            cursor = self.client()[db][collection].find(
                query, {name: 1 for name in policy.fields} | ({'_id': 0} if '_id' not in policy.fields else {}),
                max_time_ms=3000, batch_size=min(limit + 1, 30),
            ).sort([(policy.sort, -1), ('_id', -1)]).hint(policy.index).limit(limit + 1)
            try:
                for item in cursor:
                    if len(documents) >= limit:
                        truncated = True
                        break
                    # Re-project in Python too: a mock or unexpected driver
                    # result cannot bypass the same browser privacy boundary.
                    item = {key: '[非表示]' if isinstance(item[key], (dict, list, tuple, bytes)) else safe_value(item[key], date_mode=self.config.db_date_mode)
                            for key in policy.fields if key in item}
                    item_size = len(json.dumps(item, ensure_ascii=False).encode())
                    if size + item_size > MAX_RESPONSE_BYTES - 16384:
                        truncated = True
                        break
                    documents.append(item)
                    size += item_size
            finally:
                cursor.close()
        except PyMongoError:
            raise DashboardError('database_query_failed', 503) from None
        return {'database': db, 'collection': collection, 'documents': documents,
                'retrieved_count': len(documents), 'truncated': truncated}

    def orders(self, limit=50, identifier=None):
        db = self.config.order_database
        if not self.config.order_schema_confirmed or not db or self.config.db_date_mode == 'unconfirmed':
            raise DashboardError('order_schema_not_confirmed', 503)
        needed = {(db, 'OrderData'), (db, 'OrderActionData')}
        if not needed <= self.config.policies.keys():
            raise DashboardError('order_collections_not_allowed', 403)
        if self.config.policies[(db, 'OrderData')].sort != 'record_date':
            raise DashboardError('order_schema_not_confirmed', 503)
        if identifier is None:
            result = self.documents(db, 'OrderData', {}, bounded_int(limit, 50))
            result['notification_evidence'] = 'unknown'
            return result
        query = equal_filter({'_id': identifier}, {'_id'})
        result = self.documents(db, 'OrderData', {'_id': str(query['_id'])}, 1)
        if not result['documents']:
            raise DashboardError('order_not_found', 404)
        actions = self.documents(db, 'OrderActionData', {'record_id': identifier}, 100)
        return {'order': result['documents'][0], 'actions': actions['documents'],
                'actions_truncated': actions['truncated'], 'notification_evidence': 'unknown',
                'note': '注文・関連履歴です。通知受付・受理・着信を示す台帳ではありません。'}

    def close(self):
        if self._client is not None:
            self._client.close()
