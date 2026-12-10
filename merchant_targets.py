"""Shared merchant recipient validation; no transport, secrets or DB writes."""
import hashlib
import json
import re


class ToolError(Exception):
    """Codes contain no recipient, message, URI, key or provider body."""


def valid_loginid(value):
    if not isinstance(value, str):
        raise ToolError('invalid_loginid')
    value = value.strip()
    if not value or len(value) > 128 or any(ord(c) < 32 for c in value):
        raise ToolError('invalid_loginid')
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


def merchant_fingerprint(tokens, sound_setting):
    return hashlib.sha256(json.dumps([sorted(tokens), str(sound_setting)],
                                    separators=(',', ':')).encode()).hexdigest()
