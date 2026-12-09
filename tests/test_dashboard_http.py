import asyncio
import json
import threading
import unittest
from unittest.mock import MagicMock

from tornado.httpclient import HTTPRequest
from tornado.testing import AsyncHTTPTestCase, gen_test

from dashboard_core import Config
from ops_dashboard import State, make_application


class DashboardHTTPTests(AsyncHTTPTestCase):
    def get_app(self):
        self.helper = MagicMock(return_value={'services': [], 'records': []})
        self.db = MagicMock()
        self.db.metadata.return_value = {'enabled': False, 'databases': []}
        self.db.status.return_value = {'state': 'not_configured'}
        self.db.documents.return_value = {'documents': [{'_id': 'a' * 24}], 'retrieved_count': 1}
        self.state = State(Config(cookie_secret='x' * 40), self.helper, self.db)
        return make_application(self.state)

    def setUp(self):
        super().setUp()
        self.state.config.origin = self.get_url('').rstrip('/')

    def tearDown(self):
        self.state.close()
        super().tearDown()

    def session(self, user='synthetic-user'):
        response = self.fetch('/ops/api/session', headers={'X-Remote-User': user})
        self.assertEqual(response.code, 200)
        csrf = json.loads(response.body)['data']['csrf']
        cookie = response.headers.get_list('Set-Cookie')[0].split(';')[0]
        return {'X-Remote-User': user, 'Cookie': cookie, 'X-CSRF-Token': csrf,
                'Origin': self.state.config.origin, 'Content-Type': 'application/json'}

    def test_all_real_routes_and_static_require_proxy_user(self):
        for path in ['/ops/', '/ops/assets/dashboard.css', '/ops/assets/dashboard.js',
                     '/ops/api/session', '/ops/api/apps', '/ops/api/summary', '/ops/api/logs',
                     '/ops/api/schedules', '/ops/api/db', '/ops/api/db/status',
                     '/ops/api/orders', '/ops/api/orders/' + 'a' * 24, '/ops/api/unknown']:
            with self.subTest(path=path):
                self.assertEqual(self.fetch(path).code, 401)

    def test_removed_order_routes_are_not_found_without_database_access(self):
        for path in ['/ops/api/orders', '/ops/api/orders/' + 'a' * 24]:
            with self.subTest(path=path):
                self.assertEqual(self.fetch(path, headers={'X-Remote-User': 'synthetic-user'}).code, 404)
        self.db.orders.assert_not_called()
        self.db.documents.assert_not_called()
        self.helper.assert_not_called()

    def test_notification_endpoints_require_csrf_and_do_not_enable_app_controls(self):
        for path in ['preview', 'send']:
            response = self.fetch('/ops/api/notification-tests/' + path, method='POST', body='{}', headers={'X-Remote-User': 'synthetic-user'})
            self.assertEqual(response.code, 403)
        headers = self.session()
        response = self.fetch('/ops/api/notification-tests/preview', method='POST', body='{}', headers=headers)
        self.assertEqual(response.code, 403)
        self.assertEqual(json.loads(response.body)['error'], 'notification_tests_disabled')
        response = self.fetch('/ops/api/apps', method='POST', body='{}', headers=headers)
        self.assertEqual(response.code, 403)

    def test_notification_http_flow_requires_confirmed_single_use_plan(self):
        import time
        from unittest.mock import MagicMock
        self.state.config.notification_tests_enabled = True
        self.state.notifications.enabled = True
        sender = MagicMock(side_effect=lambda p: {'outcome': 'preview' if p['action'] == 'preview' else 'provider_response_received', 'operation': 'sms', 'target_count': 1})
        self.state.notifications.sender = sender
        headers = self.session()
        payload = {'kind': 'sms', 'phone': '09000000000', 'text': 'synthetic text'}
        response = self.fetch('/ops/api/notification-tests/preview', method='POST', headers=headers, body=json.dumps(payload))
        self.assertEqual(response.code, 202)
        job_id = json.loads(response.body)['data']['job_id']
        for _ in range(100):
            job = json.loads(self.fetch('/ops/api/notification-tests/jobs/' + job_id, headers=headers).body)['data']
            if job['state'] == 'completed': break
            time.sleep(.005)
        plan = job['result']['confirmation_id']
        response = self.fetch('/ops/api/notification-tests/send', method='POST', headers=headers, body=json.dumps({'confirmation_id': plan, 'confirmed': False}))
        self.assertEqual(response.code, 403)
        self.assertEqual(sender.call_count, 1)
        body = json.dumps({'confirmation_id': plan, 'confirmed': True})
        self.assertEqual(self.fetch('/ops/api/notification-tests/send', method='POST', headers=headers, body=body).code, 202)
        self.assertEqual(self.fetch('/ops/api/notification-tests/send', method='POST', headers=headers, body=body).code, 409)
        self.assertEqual(sender.call_count, 2)

    def test_order_ui_and_handlers_are_removed(self):
        html = self.fetch('/ops/', headers={'X-Remote-User': 'synthetic-user'}).body.decode()
        script = self.fetch('/ops/assets/dashboard.js', headers={'X-Remote-User': 'synthetic-user'}).body.decode()
        self.assertNotIn('注文', html)
        self.assertNotIn('orders', html)
        self.assertNotIn('orders', script)
        for label in ['サービス・プロセス', 'ログ', '定期処理']:
            self.assertIn(label, html)

    def test_health_has_no_db_or_helper_work_and_has_security_headers(self):
        response = self.fetch('/ops/api/health')
        self.assertEqual(response.code, 200)
        self.assertEqual(json.loads(response.body)['data'], {'service': 'weblink-ops-dashboard'})
        self.helper.assert_not_called()
        self.db.status.assert_not_called()
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])

    def test_authenticated_static_has_csp_and_no_external_cdn(self):
        response = self.fetch('/ops/', headers={'X-Remote-User': 'synthetic-user'})
        self.assertEqual(response.code, 200)
        self.assertNotIn('https://', response.body.decode())
        self.assertIn('/ops/assets/dashboard.js', response.body.decode())
        script = self.fetch('/ops/assets/dashboard.js', headers={'X-Remote-User': 'synthetic-user'})
        self.assertNotIn('innerHTML', script.body.decode())
        self.assertNotIn('insertAdjacentHTML', script.body.decode())

    def test_csrf_cookie_token_origin_and_user_binding(self):
        valid = self.session()
        for removed in ['Cookie', 'X-CSRF-Token', 'Origin']:
            headers = dict(valid)
            headers.pop(removed)
            response = self.fetch('/ops/api/db/documents', method='POST', body='{}', headers=headers)
            self.assertEqual(response.code, 403)
        for changes in [{'Origin': 'https://evil.example.invalid'}, {'X-CSRF-Token': 'wrong'},
                        {'X-Remote-User': 'different-user'}, {'Cookie': 'weblink_ops_session=forged'}]:
            response = self.fetch('/ops/api/db/documents', method='POST', body='{}', headers=valid | changes)
            self.assertEqual(response.code, 403)
        # A forwarded-proto header cannot substitute for the configured origin.
        response = self.fetch('/ops/api/db/documents', method='POST', body='{}',
                              headers=valid | {'Origin': 'https://evil.example.invalid', 'X-Forwarded-Proto': 'https'})
        self.assertEqual(response.code, 403)
        self.db.documents.assert_not_called()

    def test_session_cookies_strict_httponly_and_secure_for_https(self):
        self.state.config.origin = 'https://ops.example.invalid'
        response = self.fetch('/ops/api/session', headers={'X-Remote-User': 'synthetic-user'})
        cookie = response.headers.get_list('Set-Cookie')[0]
        for flag in ['HttpOnly', 'SameSite=Strict', 'Secure', 'Path=/ops/']:
            self.assertIn(flag, cookie)

    def test_valid_search_and_application_control_always_denied(self):
        headers = self.session()
        payload = {'database': 'Approved', 'collection': 'MerchantBaseData', 'filter': {'merchant_code': 10}, 'limit': 30}
        response = self.fetch('/ops/api/db/documents', method='POST', body=json.dumps(payload), headers=headers)
        self.assertEqual(response.code, 200)
        self.db.documents.assert_called_once_with('Approved', 'MerchantBaseData', {'merchant_code': 10}, 30)
        for action in ['start', 'stop', 'restart']:
            response = self.fetch('/ops/api/apps', method='POST', body=json.dumps({'action': action, 'app': 'weblink'}), headers=headers)
            self.assertEqual(response.code, 403)
            self.assertEqual(json.loads(response.body)['error'], 'application_controls_disabled')
        self.helper.assert_not_called()

    def test_query_control_and_log_path_options_denied(self):
        for path in ['apps?node=other', 'summary?url=https://example.invalid',
                     'logs?unit=../../etc/shadow', 'logs?source=file&path=/etc/shadow',
                     'logs?unit=weblink&lines=501', 'logs?search=' + 'a' * 121]:
            with self.subTest(path=path):
                self.assertIn(self.fetch('/ops/api/' + path, headers={'X-Remote-User': 'synthetic-user'}).code, {400, 403})
        self.helper.assert_not_called()

    def test_request_size_and_unknown_query_options(self):
        headers = self.session()
        for body in ['[]', 'null', '{', json.dumps({'database': 'x' * 20000}),
                     json.dumps({'database': 'Approved', 'collection': 'MerchantBaseData', 'aggregate': []})]:
            response = self.fetch('/ops/api/db/documents', method='POST', body=body, headers=headers)
            self.assertEqual(response.code, 400)
        self.db.documents.assert_not_called()

    def test_response_byte_limit_is_enforced(self):
        self.helper.return_value = {'oversized': 'x' * (1024 * 1024)}
        response = self.fetch('/ops/api/summary', headers={'X-Remote-User': 'synthetic-user'})
        self.assertEqual(response.code, 503)
        self.assertEqual(json.loads(response.body)['error'], 'response_limit_exceeded')
        self.assertLess(len(response.body), 1024)

    def test_audit_does_not_include_search_or_arbitrary_path_values(self):
        with self.assertLogs(level='INFO') as logs:
            self.fetch('/ops/api/logs?search=synthetic-private-value', headers={'X-Remote-User': 'synthetic-user'})
            self.fetch('/ops/api/synthetic-private-path', headers={'X-Remote-User': 'synthetic-user'})
        output = '\n'.join(logs.output)
        self.assertNotIn('synthetic-private-value', output)
        self.assertNotIn('synthetic-private-path', output)
        self.assertIn('weblink.service', output)

    @gen_test
    async def test_slow_db_does_not_block_health_or_system_status(self):
        release = threading.Event()
        self.db.status.side_effect = lambda: (release.wait(1), {'state': 'unavailable'})[1]
        client = self.get_http_client()
        pending = client.fetch(HTTPRequest(self.get_url('/ops/api/db/status'), headers={'X-Remote-User': 'synthetic-user'}))
        try:
            await asyncio.sleep(.01)
            healthy = await asyncio.wait_for(client.fetch(self.get_url('/ops/api/health')), .3)
            apps = await asyncio.wait_for(client.fetch(HTTPRequest(self.get_url('/ops/api/apps'), headers={'X-Remote-User': 'synthetic-user'})), .3)
            self.assertEqual(healthy.code, 200)
            self.assertEqual(apps.code, 200)
        finally:
            release.set()
            await pending


if __name__ == '__main__':
    unittest.main()
