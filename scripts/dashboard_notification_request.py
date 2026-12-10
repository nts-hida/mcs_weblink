#!/usr/bin/python3 -I
"""Build a normal authenticated POST to the live nginx /out_bound endpoint."""
import http.client
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
if not (Path(__file__).resolve().parent / 'notification_test_tool.py').is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from merchant_targets import merchant_fingerprint
from notification_test_tool import (ToolError, load_environment, normalized_tokens,
    read_merchant, run_apns, run_sms, valid_loginid, valid_text, required,
    apply_karaden_response, safe_provider_code, safe_message_id)


def post_out_bound(settings, payload, connection_factory=http.client.HTTPConnection):
    request = dict(payload, id=required(settings, 'WEBLINK_INBOUND_ID'),
                   password=required(settings, 'WEBLINK_INBOUND_PASSWORD'))
    connection = connection_factory('127.0.0.1', 8080, timeout=20)
    try:
        connection.request('POST', '/out_bound', body=json.dumps(request, ensure_ascii=False).encode(),
                           headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ToolError('out_bound_response_too_large')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ToolError('invalid_out_bound_response')
        # Only the normal API's public response fields leave this process.
        allowed = {}
        for name in ['result', 'response', 'return_class', 'mode', 'process_date']:
            value = data.get(name)
            if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_:/ .-]{0,100}', value):
                allowed[name] = value
        allowed['karaden_status'] = safe_provider_code(data.get('karaden_status'))
        allowed['karaden_message_id'] = safe_message_id(data.get('karaden_message_id'))
        count = data.get('notification_target_count')
        if type(count) is int and 0 <= count <= 1000:
            allowed['notification_target_count'] = count
        return response.status, allowed
    finally:
        connection.close()


def execute(payload, settings, merchant_reader=read_merchant, apns=run_apns,
            sms=run_sms, inbound=post_out_bound):
    if not isinstance(payload, dict) or payload.get('action') not in {'preview', 'send'}:
        raise ToolError('invalid_notification_test')
    send, kind = payload['action'] == 'send', payload.get('kind')
    allowed = {'kind', 'action', 'text', 'loginid', 'environment', 'expected_snapshot', 'expected_target_count'} if kind == 'apns' else {'kind', 'action', 'text', 'phone'}
    if kind not in {'apns', 'sms'} or set(payload) - allowed:
        raise ToolError('invalid_notification_test')
    if kind == 'sms':
        # Preview is input validation only. Neither branch calls a provider here.
        result = sms(settings, payload.get('phone'), payload.get('text'), send=False)
        from notification_test_tool import domestic_phone
        request = {'class': 'K', 'mode': '2', 'body': payload['text'],
                   'distribution_list': [{'number': domestic_phone(payload['phone'])}]}
    else:
        loginid, text = valid_loginid(payload.get('loginid')), valid_text(payload.get('text'))
        if payload.get('environment') != 'production':
            raise ToolError('out_bound_environment_is_server_managed')
        merchant = merchant_reader(settings, loginid)
        tokens = normalized_tokens(merchant.get('apple_notif_token_array'), 1000)
        snapshot = merchant_fingerprint(tokens, merchant.get('sound_setting', '1'))
        if send and payload.get('expected_snapshot') != snapshot:
            raise ToolError('merchant_targets_changed_preview_again')
        result = apns(settings, loginid, text, send=False, environment='production',
                      max_targets=1000, merchant_reader=lambda *_: merchant)
        result['_snapshot'] = snapshot
        request = {'class': 'A', 'mode': '2', 'title': 'TO_OA_MESSAGE',
                   'merchant_loginid': loginid, 'body': text, 'recipient_fingerprint': snapshot}
    result.update(request_path='/out_bound', request_class=request['class'], request_mode='2')
    if not send:
        return result
    result.pop('_snapshot', None)
    result.update(dry_run=False, results=[])
    try:
        status, response = inbound(settings, request)
    except ToolError:
        raise
    except Exception:
        result.update(outcome='unknown', error='out_bound_transport_error')
        return result
    result.update(http_status=status, out_bound_response=response)
    if status == 503 and response.get('response') == 'delivery_disabled':
        result.update(outcome='rejected', error='out_bound_delivery_disabled')
    elif status >= 400 or response.get('result') != 'ok' or response.get('response') != 'ok':
        result.update(outcome='rejected', error='out_bound_request_rejected')
    elif kind == 'sms':
        apply_karaden_response(result, status, response.get('karaden_status'), response.get('karaden_message_id'))
    else:
        # Existing OA delivery is asynchronous: the API does not return APNs results.
        result.update(outcome='submitted', target_count=response.get('notification_target_count', result['target_count']),
                      provider_accepted=None, device_delivery_confirmed=False)
    return result


def main():
    try:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise ToolError('request_too_large')
        payload = json.loads(raw)
        settings = load_environment('/etc/weblink/weblink.env')
        result = execute(payload, settings)
    except ToolError as error:
        result = {'outcome': 'error', 'error': str(error)}
    except Exception:
        result = {'outcome': 'unknown', 'error': 'out_bound_transport_error'}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
