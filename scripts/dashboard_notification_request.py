#!/usr/bin/python3 -I
"""Fixed stdin-only sender, invoked as weblink by the Dashboard's exact sudo rule."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
# In a source checkout only, allow offline tests to load the shared tool.
if not (Path(__file__).resolve().parent / 'notification_test_tool.py').is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from notification_test_tool import (ToolError, load_environment, normalized_tokens,
                                    read_merchant, run_apns, run_sms, valid_loginid, valid_text)


def execute(payload, settings, merchant_reader=read_merchant, apns=run_apns, sms=run_sms):
    if not isinstance(payload, dict) or payload.get('action') not in {'preview', 'send'}:
        raise ToolError('invalid_notification_test')
    send = payload['action'] == 'send'
    kind = payload.get('kind')
    allowed = {'kind', 'action', 'text', 'loginid', 'environment', 'expected_snapshot', 'expected_target_count'} if kind == 'apns' else {'kind', 'action', 'text', 'phone'}
    if kind not in {'apns', 'sms'} or set(payload) - allowed:
        raise ToolError('invalid_notification_test')
    if kind == 'sms':
        return sms(settings, payload.get('phone'), payload.get('text'), send=send)
    payload = dict(payload)
    payload['loginid'] = valid_loginid(payload.get('loginid'))
    payload['text'] = valid_text(payload.get('text'))
    if payload.get('environment') not in {'production', 'sandbox'}:
        raise ToolError('invalid_apns_options')
    merchant = merchant_reader(settings, payload['loginid'])
    tokens = normalized_tokens(merchant.get('apple_notif_token_array'), 1000)
    snapshot = hashlib.sha256(json.dumps([sorted(tokens), str(merchant.get('sound_setting', '1'))],
                                        separators=(',', ':')).encode()).hexdigest()
    if send and payload.get('expected_snapshot') != snapshot:
        raise ToolError('merchant_targets_changed_preview_again')
    result = apns(settings, payload.get('loginid'), payload.get('text'), send=send,
                  environment=payload.get('environment'), max_targets=1000, workers=4,
                  merchant_reader=lambda *_: merchant)
    if not send:
        result['_snapshot'] = snapshot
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
        result = {'outcome': 'unknown', 'error': 'test_sender_unavailable'}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
