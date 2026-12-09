"""Operator-run APNs/SMS tests; no business handler imports or service changes.

Default mode only previews (APNs preview reads the merchant record). --send is
the explicit, process-local request to send. Never modifies the production
WEBLINK_ENABLE_DELIVERY value, files, DB records, cron, or systemd services.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import getpass
import json
import logging
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import unicodedata
from urllib.parse import urlsplit

from pymongo import MongoClient

JST = dt.timezone(dt.timedelta(hours=9), 'JST')
TEST_STATUS = '101010101010'
DEFAULT_APNS_TEXT = 'HTTP/2によるプッシュ送信テスト'
SMS_TEXT_FIELDS = ('DocomoMessage', 'SoftbankMessage', 'RakutenMessage', 'AuMessage', 'OptionMessage')
# Contract's legacy API specification v3.1.5, sections 2.1.2-2.1.3.
# HTTP 200 means API connectivity; only body status 100 means acceptance.
KARADEN_FAILURES = {
    201: 'karaden_authentication_failed',
    202: 'karaden_invalid_phone', 203: 'karaden_recipient_restricted',
    204: 'karaden_invalid_permit_date', 205: 'karaden_invalid_tracking_code',
    207: 'karaden_short_url_unavailable', 208: 'karaden_invalid_short_url_flag',
    210: 'karaden_country_not_supported', 211: 'karaden_invalid_carrier',
    212: 'karaden_invalid_deadline', 213: 'karaden_deadline_expired',
    301: 'karaden_docomo_message_invalid', 302: 'karaden_softbank_message_invalid',
    303: 'karaden_au_message_invalid', 304: 'karaden_option_message_invalid',
    701: 'karaden_short_url_failed', 999: 'karaden_provider_internal_error',
}
APNS_REASONS = frozenset({
    'BadDeviceToken', 'DeviceTokenNotForTopic', 'BadTopic', 'TopicDisallowed',
    'Unregistered', 'InvalidProviderToken', 'ExpiredProviderToken',
    'MissingProviderToken', 'BadCertificate', 'BadCertificateEnvironment',
    'PayloadEmpty', 'PayloadTooLarge', 'BadPriority', 'BadPushType',
    'TooManyRequests', 'TooManyProviderTokenUpdates', 'InternalServerError',
    'ServiceUnavailable', 'Shutdown',
})


class ToolError(Exception):
    """Codes contain no recipient, message, URI, key or provider body."""


def required(settings, name):
    value = settings.get(name)
    if not isinstance(value, str) or not value or value == 'REPLACE_ME':
        raise ToolError('missing_setting:' + name)
    return value


def load_environment(path):
    """Read a documented single-line EnvironmentFile subset; never source it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, os.geteuid()} or
                info.st_mode & 0o027 or info.st_size > 131072):
            raise ToolError('unsafe_environment_file')
        with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as stream:
            text = stream.read(131073)
    finally:
        os.close(fd)
    result = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith(('#', ';')):
            continue
        if '=' not in line:
            raise ToolError('unsupported_environment_format')
        name, raw = line.split('=', 1)
        name, raw = name.strip(), raw.strip()
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or name in result:
            raise ToolError('invalid_environment_assignment')
        if raw.startswith(('"', "'")):
            try:
                parts = shlex.split(raw, comments=False, posix=True)
            except ValueError:
                raise ToolError('unsupported_environment_format') from None
            if len(parts) != 1:
                raise ToolError('unsupported_environment_format')
            result[name] = parts[0]
        else:
            if '\\' in raw:
                raise ToolError('unsupported_environment_format')
            result[name] = raw
    return result


def valid_text(text):
    if not isinstance(text, str) or not text.strip() or '\x00' in text:
        raise ToolError('empty_or_invalid_text')
    if len(text) > 4096 or len(text.encode('utf-8')) > 16384:
        raise ToolError('text_too_large')
    return text


def valid_loginid(value):
    if not isinstance(value, str):
        raise ToolError('invalid_loginid')
    value = value.strip()
    if not value or len(value) > 128 or any(ord(c) < 32 for c in value):
        raise ToolError('invalid_loginid')
    return value


def domestic_phone(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ToolError('invalid_phone')
    value = unicodedata.normalize('NFKC', value)
    value = re.sub(r'[\s()\-]', '', value)
    if value.startswith('+81'):
        value = '0' + value[3:]
    # Format check only, not a carrier or SMS-capability lookup.
    if not re.fullmatch(r'0[0-9]{9,10}', value):
        raise ToolError('invalid_phone')
    return value


def normalized_tokens(value, maximum):
    if not isinstance(value, list) or len(value) > 1000:
        raise ToolError('invalid_merchant_token_array')
    result, seen = [], set()
    for token in value:
        if not isinstance(token, str):
            raise ToolError('invalid_merchant_token')
        token = token.replace('&lt;', '').replace('&gt;', '').replace('<', '').replace('>', '')
        token = ''.join(token.split()).lower()
        if not token:
            continue
        if len(token) > 512 or not re.fullmatch(r'[0-9a-f]+', token):
            raise ToolError('invalid_merchant_token')
        if token not in seen:
            result.append(token)
            seen.add(token)
    if not result:
        raise ToolError('merchant_has_no_push_tokens')
    if len(result) > maximum:
        raise ToolError('too_many_merchant_targets')
    return result


def read_merchant(settings, loginid, client_factory=MongoClient):
    try:
        hosts = json.loads(required(settings, 'MONGODB_HOSTS'))
    except ValueError:
        raise ToolError('invalid_mongodb_hosts') from None
    if not isinstance(hosts, list) or not hosts or any(not isinstance(x, str) for x in hosts):
        raise ToolError('invalid_mongodb_hosts')
    client = None
    try:
        client = client_factory(
            hosts, username=required(settings, 'MONGODB_USERNAME'),
            password=required(settings, 'MONGODB_PASSWORD'),
            authSource=required(settings, 'MONGODB_AUTH_SOURCE'),
            tls=settings.get('MONGODB_TLS', '0') == '1', connect=False,
            serverSelectionTimeoutMS=5000, connectTimeoutMS=3000,
            socketTimeoutMS=5000, maxPoolSize=1,
        )
        collection = client[required(settings, 'MONGODB_DATABASE')]['MerchantBaseData']
        cursor = collection.find(
            {'loginid': loginid}, {'_id': 0, 'apple_notif_token_array': 1, 'sound_setting': 1},
            max_time_ms=3000,
        ).limit(2)
        try:
            matches = list(cursor)
        finally:
            cursor.close()
        if not matches:
            raise ToolError('merchant_not_found')
        if len(matches) != 1:
            raise ToolError('merchant_loginid_not_unique')
        return matches[0]
    except ToolError:
        raise
    except Exception:
        raise ToolError('merchant_lookup_failed') from None
    finally:
        if client is not None:
            client.close()


def apns_parameters(text, sound_setting):
    sound = {'1': 'type11.aif', '2': 'type12.aif', '3': 'type13.aif'}.get(str(sound_setting), 'type11.aif')
    parameters = {'content_available': False, 'sound': sound, 'action_loc_key': 'msg',
                  'badge': 1, 'loc_args': [TEST_STATUS, '']}
    payload = {'aps': {'alert': {'body': text, 'action-loc-key': 'msg', 'loc-args': [TEST_STATUS, '']},
                       'badge': 1, 'sound': sound}}
    if len(json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')) > 4096:
        raise ToolError('apns_payload_too_large')
    return parameters


def new_oa_client(settings, environment):
    from apns_client import APNsClient
    return APNsClient(team_id=required(settings, 'APNS_OA_TEAM_ID'),
                      bundle_id=required(settings, 'APNS_OA_BUNDLE_ID'),
                      auth_key_id=required(settings, 'APNS_OA_KEY_ID'),
                      auth_key_filepath=required(settings, 'APNS_OA_KEY_FILE'),
                      use_sandbox=environment == 'sandbox')


def run_apns(settings, loginid, text=DEFAULT_APNS_TEXT, *, send=False,
             environment='production', max_targets=100, workers=1,
             merchant_reader=read_merchant, client_factory=new_oa_client):
    loginid, text = valid_loginid(loginid), valid_text(text)
    if environment not in {'production', 'sandbox'} or type(max_targets) is not int or not 1 <= max_targets <= 1000:
        raise ToolError('invalid_apns_options')
    if type(workers) is not int or not 1 <= workers <= 4:
        raise ToolError('invalid_apns_options')
    merchant = merchant_reader(settings, loginid)
    tokens = normalized_tokens(merchant.get('apple_notif_token_array'), max_targets)
    parameters = apns_parameters(text, merchant.get('sound_setting', '1'))
    result = {'operation': 'apns', 'dry_run': not send, 'environment': environment,
              'loginid_hint': loginid[:2] + '***' + loginid[-2:] if len(loginid) >= 6 else '*' * len(loginid),
              'target_count': len(tokens), 'test_status': TEST_STATUS,
              'text_characters': len(text), 'outcome': 'preview',
              'results': [], 'device_delivery_confirmed': False}
    if not send:
        return result
    try:
        client = client_factory(settings, environment)
    except ToolError:
        raise
    except Exception:
        raise ToolError('apns_configuration_unusable') from None
    def send_one(target):
        index, token = target
        item = {'target_index': index}
        try:
            response = client.send_message(token, text, **parameters)
            status = getattr(response, 'status', None)
            item.update(outcome='accepted' if status == 200 else 'unknown',
                        http_status=status if type(status) is int and 100 <= status <= 599 else None)
        except Exception as error:
            status = getattr(error, 'status', None)
            known_status = type(status) is int and 400 <= status <= 599
            reason = getattr(error, 'reason', None)
            item.update(outcome='rejected' if known_status and status < 500 else 'unknown',
                        http_status=status if known_status else None,
                        reason=reason if isinstance(reason, str) and reason in APNS_REASONS else 'provider_error')
        return item
    if workers == 1:
        result['results'] = [send_one(target) for target in enumerate(tokens, 1)]
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='apns-test') as pool:
            result['results'] = list(pool.map(send_one, enumerate(tokens, 1)))
    result['accepted_count'] = sum(x['outcome'] == 'accepted' for x in result['results'])
    result['outcome'] = 'accepted' if result['accepted_count'] == len(tokens) else 'incomplete'
    return result


def sms_form(settings, phone, text):
    return {'Token': required(settings, 'KARADEN_PUSH_ACCESS_KEY'), 'To': phone,
            'SecurityCode': required(settings, 'KARADEN_SECURITY_CODE'),
            **{name: text for name in SMS_TEXT_FIELDS}}


def safe_provider_code(value):
    if type(value) is int and 0 <= value <= 999999:
        return str(value)
    if isinstance(value, str) and (re.fullmatch(r'[0-9]{1,6}', value) or value.lower() in {'ok', 'success', 'accepted', 'error', 'failed', 'failure', 'fail'}):
        return value
    return None


def safe_message_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value):
        return None
    if re.fullmatch(r'0[0-9]{9,10}', value):
        return '[非表示]'
    return value


def run_sms(settings, phone, text, *, send=False, session_factory=None):
    phone, text = domestic_phone(phone), valid_text(text)
    result = {'operation': 'sms', 'dry_run': not send, 'target_count': 1,
              'phone_hint': phone[:3] + '*' * (len(phone) - 7) + phone[-4:],
              'text_characters': len(text), 'outcome': 'preview',
              'device_delivery_confirmed': False}
    if not send:
        return result
    form = sms_form(settings, phone, text)
    endpoint = required(settings, 'KARADEN_API_URL')
    url = urlsplit(endpoint)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment:
        raise ToolError('sms_endpoint_must_be_https_without_userinfo')
    if session_factory is None:
        import requests
        session_factory = requests.Session
    try:
        with session_factory() as session:
            session.trust_env = False
            with session.post(endpoint, data=form, timeout=(5.0, 7.5),
                              allow_redirects=False, stream=True, verify=True) as response:
                status = response.status_code
                result['http_status'] = status
                body = bytearray()
                for part in response.iter_content(chunk_size=8192):
                    body.extend(part)
                    if len(body) > 65536:
                        result.update(outcome='unknown', error='provider_response_too_large')
                        return result
                try:
                    payload = json.loads(body)
                except (ValueError, UnicodeError):
                    result.update(outcome='unknown', error='invalid_provider_response')
                    return result
                if not isinstance(payload, dict):
                    result.update(outcome='unknown', error='invalid_provider_response')
                    return result
                result['karaden_status'] = safe_provider_code(payload.get('status'))
                result['karaden_message_id'] = safe_message_id(payload.get('messageId'))
                code = result['karaden_status']
                if not 200 <= status < 300:
                    result['outcome'] = 'http_error'
                elif code == '100':
                    result.update(outcome='accepted', provider_accepted=True)
                elif code and code.isdecimal() and 201 <= int(code) <= 999:
                    result.update(outcome='rejected', provider_accepted=False,
                                  error=KARADEN_FAILURES.get(int(code), 'karaden_request_rejected'))
                else:
                    result.update(outcome='unknown', error='unrecognized_karaden_status')
    except Exception:
        # A timeout can follow acceptance; never claim not_sent or auto-retry.
        result.update(outcome='unknown', error='sms_transport_error')
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default text may echo user input (phone or SMS text).
        self.print_usage(sys.stderr)
        self.exit(2, '引数が不正です。--helpで使い方を確認してください。\n')


def parser():
    root = Parser(description='WebLink通知テスト。通常はプレビュー、--send指定時だけ送信します。')
    root.add_argument('--env-file', type=Path, help='秘密値を含むEnvironmentFile（sourceしません）')
    commands = root.add_subparsers(dest='operation', required=True)
    for name in ['apns', 'sms']:
        sub = commands.add_parser(name)
        sub.add_argument('--send', action='store_true', help='今回のプロセスだけ実送信する')
        text = sub.add_mutually_exclusive_group()
        text.add_argument('--text-file', type=Path, help='UTF-8本文ファイル')
        text.add_argument('--text-stdin', action='store_true', help='標準入力をUTF-8本文として読む')
        if name == 'apns':
            sub.add_argument('--loginid', help='MerchantBaseData.loginidの完全一致値（省略時は対話入力）')
            sub.add_argument('--environment', choices=['production', 'sandbox'], default='production')
            sub.add_argument('--max-targets', type=int, default=100)
        else:
            sub.add_argument('--phone', help='国内形式または+81の電話番号（省略時は対話入力）')
    return root


def prompt(label):
    if not sys.stdin.isatty():
        raise ToolError('interactive_input_required_or_use_options')
    return getpass.getpass(label)


def read_text(args):
    if args.text_file is not None:
        # No automatic newline stripping: the specified SMS text is preserved.
        if not args.text_file.is_file() or args.text_file.stat().st_size > 16384:
            raise ToolError('text_file_missing_or_too_large')
        return args.text_file.read_text(encoding='utf-8')
    if args.text_stdin:
        text = sys.stdin.read(16385)
        return valid_text(text)
    if args.operation == 'apns':
        return DEFAULT_APNS_TEXT
    return prompt('SMS本文（入力内容は非表示）: ')


def main(argv=None):
    args = parser().parse_args(argv)
    for name in ['httpx', 'httpcore', 'urllib3', 'pymongo']:
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        settings = dict(os.environ)
        if args.env_file is not None:
            settings.update(load_environment(args.env_file))
        if args.operation == 'apns':
            loginid = args.loginid or prompt('加盟店ログインID（入力内容は非表示）: ')
            result = run_apns(settings, loginid, read_text(args), send=args.send,
                              environment=args.environment, max_targets=args.max_targets)
        else:
            phone = args.phone or prompt('電話番号（入力内容は非表示）: ')
            result = run_sms(settings, phone, read_text(args), send=args.send)
        result['process_date'] = dt.datetime.now(JST).isoformat()
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['outcome'] in {'preview', 'accepted', 'provider_response_received'} else 2
    except KeyboardInterrupt:
        print(json.dumps({'outcome': 'interrupted', 'delivery_status': 'unknown'}))
        return 130
    except Exception as error:
        print(json.dumps({'outcome': 'error', 'error': str(error) if isinstance(error, ToolError) else 'configuration_or_input_error'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
