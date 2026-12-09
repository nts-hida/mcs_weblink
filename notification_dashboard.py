"""Bounded, user-bound test jobs. Dashboard never reads business credentials."""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import secrets
import subprocess
import threading
import time

from dashboard_core import DashboardError, now

SENDER = ['/usr/bin/sudo', '-n', '-u', 'weblink', '/opt/weblink/venv/bin/python',
          '-I', '/opt/weblink/notification-tools/dashboard_notification_request.py']


def invoke_sender(payload):
    # Each send is bounded by the number of confirmed targets, with four APNs
    # requests at a time. Preview/SMS do not need an APNs-sized time budget.
    timeout = 30
    if payload.get('action') == 'send' and payload.get('kind') == 'apns':
        count = payload.get('expected_target_count')
        if type(count) is not int or not 1 <= count <= 1000:
            raise ValueError('invalid_confirmed_target_count')
        timeout = 60 + 30 * ((count + 3) // 4)
    process = subprocess.run(SENDER, input=json.dumps(payload, ensure_ascii=False).encode(), capture_output=True,
                             timeout=timeout, check=False,
                             env={'PATH': '/usr/bin:/usr/sbin:/bin:/sbin', 'LANG': 'C.UTF-8'})
    if process.returncode or len(process.stdout) > 262144:
        raise ValueError('sender_failed')
    result = json.loads(process.stdout)
    if not isinstance(result, dict) or not isinstance(result.get('outcome'), str):
        raise ValueError('invalid_sender_result')
    return result


class NotificationTests:
    def __init__(self, enabled=False, sender=invoke_sender, clock=time.monotonic):
        self.enabled, self.sender, self.clock = enabled, sender, clock
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='notification-test')
        self.lock = threading.Lock()
        self.jobs, self.plans = {}, {}
        self.active, self.sending = 0, False

    def _prune(self):
        current = self.clock()
        self.plans = {k: v for k, v in self.plans.items() if v['expires'] > current}
        self.jobs = {k: v for k, v in self.jobs.items() if v['state'] == 'running' or v['expires'] > current}

    def _enabled(self):
        if not self.enabled:
            raise DashboardError('notification_tests_disabled', 403)

    def preview(self, user, payload):
        self._enabled()
        kind = payload.get('kind')
        allowed = {'kind', 'loginid', 'text', 'environment'} if kind == 'apns' else {'kind', 'phone', 'text'}
        if kind not in {'apns', 'sms'} or set(payload) - allowed:
            raise DashboardError('invalid_notification_test')
        if any(not isinstance(v, str) for v in payload.values()):
            raise DashboardError('invalid_notification_test')
        if kind == 'apns' and (not payload.get('loginid', '').strip() or payload.get('environment') not in {'production', 'sandbox'}):
            raise DashboardError('invalid_notification_test')
        if kind == 'sms' and not payload.get('phone', '').strip():
            raise DashboardError('invalid_phone')
        if not payload.get('text', '').strip() or len(payload['text']) > 4096:
            raise DashboardError('empty_or_invalid_text')
        return self._submit(user, 'preview', dict(payload))

    def send(self, user, payload):
        self._enabled()
        if set(payload) != {'confirmation_id', 'confirmed'} or payload['confirmed'] is not True:
            raise DashboardError('test_confirmation_required', 403)
        identifier = payload['confirmation_id']
        if not isinstance(identifier, str):
            raise DashboardError('invalid_test_confirmation', 409)
        with self.lock:
            self._prune()
            plan = self.plans.get(identifier)
            if not plan or plan['user'] != user:
                raise DashboardError('invalid_test_confirmation', 409)
            # Allocate and consume the plan atomically before any external work.
            return self._submit_locked(user, 'send', plan['payload'], identifier)

    def _submit(self, user, phase, payload):
        with self.lock:
            self._prune()
            return self._submit_locked(user, phase, payload)

    def _submit_locked(self, user, phase, payload, plan_id=None):
        if self.active >= 2 or len(self.jobs) >= 50 or (phase == 'send' and self.sending):
            raise DashboardError('notification_test_busy', 409)
        identifier = secrets.token_urlsafe(24)
        self.jobs[identifier] = {'user': user, 'phase': phase, 'state': 'running',
                                 'target_count': payload.get('expected_target_count'), 'created_at': now(), 'expires': self.clock() + 900}
        self.active += 1
        if phase == 'send':
            self.sending = True
            del self.plans[plan_id]
        self.executor.submit(self._work, identifier, phase, dict(payload))
        return {'job_id': identifier, 'phase': phase, 'state': 'running'}

    def _work(self, identifier, phase, payload):
        try:
            result = self.sender(payload | {'action': phase})
            snapshot = result.pop('_snapshot', None)
        except Exception:
            result = {'outcome': 'unknown' if phase == 'send' else 'error', 'error': 'test_sender_unavailable'}
            snapshot = None
        with self.lock:
            if phase == 'preview' and result['outcome'] == 'preview':
                self._prune()
                if len(self.plans) >= 20:
                    result = {'outcome': 'error', 'error': 'notification_test_busy'}
                else:
                    confirmation = secrets.token_urlsafe(32)
                    self.plans[confirmation] = {'user': self.jobs[identifier]['user'],
                        'payload': payload | ({'expected_snapshot': snapshot, 'expected_target_count': result['target_count']} if payload['kind'] == 'apns' else {}),
                        'expires': self.clock() + 120}
                    result.update(confirmation_id=confirmation, expires_in_seconds=120)
            self.jobs[identifier].update(state='completed', completed_at=now(), result=result,
                                         expires=self.clock() + 900)
            logging.info('notification_test_result %s', json.dumps({'user': self.jobs[identifier]['user'], 'kind': payload['kind'], 'action': phase, 'outcome': result.get('outcome'), 'job_id': identifier}))
            self.active -= 1
            if phase == 'send':
                self.sending = False

    def status(self, user, identifier):
        self._enabled()
        with self.lock:
            self._prune()
            job = self.jobs.get(identifier)
            if not job or job['user'] != user:
                raise DashboardError('notification_test_not_found', 404)
            return {k: v for k, v in job.items() if k not in {'user', 'expires'}}

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
