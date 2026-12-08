"""The APNs operations used by WebLink, with verified TLS and HTTP/2.

Replaces gobiko.apns / hyper, whose cryptography<=3.3.2 constraint is
incompatible with the Python 3.12 migration. No network calls occur at import.
"""
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import jwt


class APNsError(RuntimeError):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason
        # Device tokens and response bodies must never enter exception messages.
        super().__init__(f'APNs rejected notification (HTTP {status})')


@dataclass(frozen=True)
class APNsResponse:
    status: int
    reason: str


class APNsClient:
    def __init__(self, team_id, bundle_id, auth_key_id, auth_key_filepath,
                 use_sandbox=False):
        self.team_id = team_id
        self.bundle_id = bundle_id
        self.auth_key_id = auth_key_id
        self.key = Path(auth_key_filepath).read_bytes()
        self.origin = ('https://api.sandbox.push.apple.com' if use_sandbox
                       else 'https://api.push.apple.com')

    def send_message(self, registration_id, alert, *, content_available=False,
                     badge=None, sound=None, action_loc_key=None, loc_key=None,
                     loc_args=None):
        if not isinstance(registration_id, str) or not re.fullmatch(r'[0-9a-fA-F]+', registration_id):
            raise ValueError('Invalid APNs token format')
        aps = {}
        if action_loc_key or loc_key or loc_args:
            alert = {'body': alert} if alert else {}
            if action_loc_key:
                alert['action-loc-key'] = action_loc_key
            if loc_key:
                alert['loc-key'] = loc_key
            if loc_args:
                alert['loc-args'] = loc_args
        if alert is not None:
            aps['alert'] = alert
        if badge is not None:
            aps['badge'] = badge
        if sound is not None:
            aps['sound'] = sound
        if content_available:
            aps['content-available'] = 1
        payload = json.dumps({'aps': aps}, separators=(',', ':'), sort_keys=True).encode()
        if len(payload) > 4096:
            raise ValueError('APNs payload exceeds 4096 bytes')
        token = jwt.encode({'iss': self.team_id, 'iat': int(time.time())}, self.key,
                           algorithm='ES256', headers={'kid': self.auth_key_id})
        background = content_available and alert is None and sound is None
        headers = {
            'authorization': 'bearer ' + token,
            'apns-topic': self.bundle_id,
            'apns-id': str(uuid.uuid4()),
            'apns-expiration': str(int(time.time()) + 2592000),
            'apns-push-type': 'background' if background else 'alert',
            'apns-priority': '5' if background else '10',
            'content-type': 'application/json',
        }
        # A fresh, bounded connection is closed on every exit. Automatic retries
        # would risk delivering the same notification twice after a timeout.
        with httpx.Client(http2=True, verify=True, trust_env=False,
                          timeout=httpx.Timeout(7.5, connect=5.0)) as client:
            response = client.post(self.origin + '/3/device/' + registration_id,
                                   content=payload, headers=headers)
        if response.http_version != 'HTTP/2':
            raise RuntimeError('APNs did not negotiate HTTP/2')
        if response.status_code != 200:
            try:
                reason = response.json().get('reason', 'Unknown')
            except (ValueError, AttributeError):
                reason = 'Unknown'
            raise APNsError(response.status_code, reason)
        return APNsResponse(200, 'Success')
