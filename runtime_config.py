"""Runtime values come from systemd EnvironmentFile; no credentials in Git."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from pymongo import MongoClient

from apns_client import APNsClient


def required(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f'Missing runtime setting: {name}')
    return value


def delivery_enabled():
    return os.environ.get('WEBLINK_ENABLE_DELIVERY', '0') == '1'


def new_database():
    hosts = json.loads(required('MONGODB_HOSTS'))
    if not isinstance(hosts, list) or not hosts or any(not isinstance(h, str) for h in hosts):
        raise RuntimeError('MONGODB_HOSTS must be a nonempty JSON array')
    client = MongoClient(
        hosts, username=required('MONGODB_USERNAME'),
        password=required('MONGODB_PASSWORD'), authSource=required('MONGODB_AUTH_SOURCE'),
        serverSelectionTimeoutMS=5000, connectTimeoutMS=5000,
        socketTimeoutMS=10000, connect=False,
        tls=os.environ.get('MONGODB_TLS', '0') == '1',
    )
    return client, client[required('MONGODB_DATABASE')]


def new_apns_client(kind, sandbox):
    if not delivery_enabled():
        raise RuntimeError('Delivery is disabled')
    prefix = f'APNS_{kind}_'
    return APNsClient(
        team_id=required(prefix + 'TEAM_ID'),
        bundle_id=required(prefix + 'BUNDLE_ID'),
        auth_key_id=required(prefix + 'KEY_ID'),
        auth_key_filepath=required(prefix + 'KEY_FILE'),
        use_sandbox=sandbox,
    )


def validate_configuration():
    for name in ['WEBLINK_INBOUND_ID', 'WEBLINK_INBOUND_PASSWORD',
                 'MONGODB_HOSTS', 'MONGODB_USERNAME', 'MONGODB_PASSWORD',
                 'MONGODB_AUTH_SOURCE', 'MONGODB_DATABASE']:
        required(name)
    if os.environ.get('WEBLINK_ENABLE_DELIVERY', '0') not in {'0', '1'}:
        raise RuntimeError('WEBLINK_ENABLE_DELIVERY must be 0 or 1')
    if delivery_enabled():
        for kind in ['OA', 'APP']:
            for field in ['TEAM_ID', 'BUNDLE_ID', 'KEY_ID', 'KEY_FILE']:
                required(f'APNS_{kind}_{field}')
            if not Path(required(f'APNS_{kind}_KEY_FILE')).is_file():
                raise RuntimeError(f'APNS_{kind}_KEY_FILE is not readable')
        for name in ['KARADEN_PUSH_ACCESS_KEY', 'KARADEN_SECURITY_CODE', 'KARADEN_API_URL']:
            required(name)
        if urlsplit(required('KARADEN_API_URL')).scheme != 'https':
            raise RuntimeError('SMS endpoint must use HTTPS')
