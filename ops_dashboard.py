"""Independent, loopback-only WebLink operations dashboard (no business imports)."""
import argparse
import ipaddress
import json
import logging
from pathlib import Path
import secrets
import socket
import subprocess

import tornado.httpserver
import tornado.ioloop
import tornado.web

from dashboard_core import BoundedWorkers, Config, DatabaseReader, DashboardError, UNITS, bounded_int, now

from notification_dashboard import NotificationTests

ROOT = Path(__file__).resolve().parent
HELPER = '/usr/local/sbin/weblink-dashboard-admin'
MAX_HELPER_BYTES = 384 * 1024


def read_admin(operation, *args):
    if operation not in {'summary', 'apps', 'logs', 'schedules'}:
        raise DashboardError('helper_operation_denied', 403)
    if operation == 'logs' and (len(args) != 2 or args[0] not in UNITS):
        raise DashboardError('unit_not_allowed', 403)
    if operation != 'logs' and args:
        raise DashboardError('helper_arguments_denied', 403)
    try:
        # Helper stdout is bounded before emission; it never emits raw journal,
        # crontab arguments or environment values. It also owns its own timeout.
        process = subprocess.run(['/usr/bin/sudo', '-n', HELPER, operation, *map(str, args)],
                                 capture_output=True, timeout=7, check=True,
                                 env={'PATH': '/usr/bin:/usr/sbin:/bin:/sbin', 'LANG': 'C.UTF-8'})
        if len(process.stdout) > MAX_HELPER_BYTES:
            raise ValueError()
        result = json.loads(process.stdout)
        if not isinstance(result, dict) or not result.get('ok'):
            raise ValueError()
        return result['data']
    except (OSError, ValueError, subprocess.SubprocessError, KeyError):
        raise DashboardError('operations_reader_unavailable', 503) from None


class State:
    def __init__(self, config, helper=read_admin, database=None, notifications=None):
        self.config, self.helper = config, helper
        self.db = database or DatabaseReader(config)
        self.notifications = notifications or NotificationTests(config.notification_tests_enabled)
        self.system_workers, self.db_workers = BoundedWorkers(4), BoundedWorkers(2)

    def close(self):
        self.system_workers.close()
        self.db_workers.close()
        self.db.close()
        self.notifications.close()


class Base(tornado.web.RequestHandler):
    @property
    def state(self):
        return self.application.settings['state']

    def set_default_headers(self):
        self.set_header('Cache-Control', 'no-store')
        self.set_header('X-Content-Type-Options', 'nosniff')
        self.set_header('X-Frame-Options', 'DENY')
        self.set_header('Referrer-Policy', 'no-referrer')
        self.set_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")

    def prepare(self):
        try:
            if not ipaddress.ip_address(self.request.remote_ip).is_loopback:
                raise tornado.web.HTTPError(403)
        except ValueError:
            raise tornado.web.HTTPError(403) from None
        if self.request.path == '/ops/api/health' and self.request.method == 'GET':
            return
        user = self.request.headers.get('X-Remote-User', '')
        if not user or len(user) > 80 or any(ord(c) < 32 for c in user):
            raise tornado.web.HTTPError(401)
        self.user = user
        if set(self.request.query_arguments) & {'node', 'peer', 'url'}:
            raise DashboardError('remote_targets_disabled', 403)
        if self.request.method not in {'GET', 'HEAD'}:
            if self.request.headers.get('Origin') != self.state.config.origin:
                raise tornado.web.HTTPError(403)
            session = self.session()
            token = self.request.headers.get('X-CSRF-Token', '')
            if not session or not token or len(token) > 128 or not secrets.compare_digest(token, session['csrf']):
                raise tornado.web.HTTPError(403)
            if self.request.method != 'POST':
                raise tornado.web.HTTPError(405)

    def session(self):
        raw = self.get_signed_cookie('weblink_ops_session', max_age_days=1 / 48)
        try:
            value = json.loads(raw) if raw else None
            if not isinstance(value, dict) or value.get('user') != self.user or not isinstance(value.get('csrf'), str):
                return None
            return value
        except (ValueError, TypeError):
            return None

    def payload(self):
        if len(self.request.body) > 16384 or self.request.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            raise DashboardError('invalid_request')
        try:
            value = json.loads(self.request.body)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, TypeError):
            raise DashboardError('invalid_request') from None

    def respond(self, data):
        body = json.dumps({'ok': True, 'node_id': self.state.config.node_id,
                           'hostname': socket.gethostname(), 'fetched_at': now(), 'data': data},
                          ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
        if len(body) > 1024 * 1024:
            raise DashboardError('response_limit_exceeded', 503)
        self.set_header('Content-Type', 'application/json; charset=utf-8')
        self.finish(body)

    def write_error(self, status_code, **kwargs):
        error = kwargs.get('exc_info', (None, None, None))[1]
        code = error.code if isinstance(error, DashboardError) else {
            400: 'invalid_request', 401: 'authentication_required', 403: 'request_denied',
            404: 'not_found', 405: 'method_not_allowed', 503: 'reader_unavailable',
        }.get(status_code, 'internal_error')
        if isinstance(error, DashboardError):
            self.set_status(error.status)
        self.set_header('Content-Type', 'application/json; charset=utf-8')
        self.finish(json.dumps({'ok': False, 'error': code,
                                'node_id': self.state.config.node_id, 'fetched_at': now()}))

    def log_exception(self, typ, value, tb):
        # Avoid Tornado's request repr / arbitrary driver exception (URI, search).
        if not isinstance(value, DashboardError) and not (isinstance(value, tornado.web.HTTPError) and value.status_code < 500):
            logging.error('dashboard internal error category=%s', typ.__name__)

    def on_finish(self):
        if self.request.path.startswith('/ops/api/') and self.request.path != '/ops/api/health':
            feature = self.request.path.split('/')[3] if len(self.request.path.split('/')) > 3 else 'unknown'
            if feature not in {'session', 'summary', 'apps', 'logs', 'schedules', 'db', 'notification-tests'}:
                feature = 'unknown'
            logging.info('dashboard audit %s', json.dumps({
                'user': getattr(self, 'user', 'unauthenticated'), 'time': now(),
                'feature': feature, 'target': getattr(self, 'audit_target', None),
                'result': self.get_status(),
            }, ensure_ascii=True))


class Health(Base):
    def get(self):
        self.respond({'service': 'weblink-ops-dashboard'})


class Session(Base):
    def get(self):
        session = self.session() or {'user': self.user, 'csrf': secrets.token_urlsafe(32)}
        self.set_signed_cookie('weblink_ops_session', json.dumps(session), path='/ops/',
                               httponly=True, secure=self.state.config.origin.startswith('https:'),
                               samesite='Strict', expires_days=1 / 48)
        self.respond({'user': self.user, 'csrf': session['csrf'], 'node_label': self.state.config.node_label,
                      'control_enabled': False, 'peers': [], 'database_enabled': self.state.config.database_enabled,
                      'notification_tests_enabled': self.state.config.notification_tests_enabled})


class Summary(Base):
    async def get(self):
        self.respond(await self.state.system_workers.run(self.state.helper, 'summary'))


class Apps(Base):
    async def get(self):
        self.respond(await self.state.system_workers.run(self.state.helper, 'apps'))

    def post(self):
        raise DashboardError('application_controls_disabled', 403)


class Logs(Base):
    async def get(self):
        if set(self.request.query_arguments) - {'unit', 'lines', 'search'}:
            raise DashboardError('unsupported_log_option')
        unit = self.get_query_argument('unit', 'weblink')
        if unit not in UNITS:
            raise DashboardError('unit_not_allowed', 403)
        self.audit_target = UNITS[unit]
        lines = bounded_int(self.get_query_argument('lines', '200'), 200, 500)
        search = self.get_query_argument('search', '')
        if len(search) > 120:
            raise DashboardError('search_too_long')
        data = await self.state.system_workers.run(self.state.helper, 'logs', unit, lines)
        if search:
            data['records'] = [x for x in data['records'] if search.casefold() in x.get('message', '').casefold()]
        data['retrieved_count'] = len(data['records'])
        self.respond(data)


class Schedules(Base):
    async def get(self):
        self.respond(await self.state.system_workers.run(self.state.helper, 'schedules'))


class DBStatus(Base):
    async def get(self):
        self.respond(await self.state.db_workers.run(self.state.db.status))


class DBMetadata(Base):
    def get(self):
        self.respond(self.state.db.metadata())


class DBDocuments(Base):
    async def post(self):
        payload = self.payload()
        if set(payload) - {'database', 'collection', 'filter', 'limit'}:
            raise DashboardError('unsupported_query_option')
        if not isinstance(payload.get('database'), str) or not isinstance(payload.get('collection'), str):
            raise DashboardError('invalid_query_target')
        result = await self.state.db_workers.run(
            self.state.db.documents, payload['database'], payload['collection'],
            payload.get('filter', {}), payload.get('limit', 30))
        if (payload['database'], payload['collection']) in self.state.config.policies:
            self.audit_target = payload['database'] + '.' + payload['collection']
        self.respond(result)


class NotificationPreview(Base):
    def post(self):
        self.set_status(202)
        self.respond(self.state.notifications.preview(self.user, self.payload()))


class NotificationSend(Base):
    def post(self):
        self.set_status(202)
        self.respond(self.state.notifications.send(self.user, self.payload()))


class NotificationJob(Base):
    def get(self, identifier):
        self.respond(self.state.notifications.status(self.user, identifier))


class Assets(Base):
    def get(self, name='index.html'):
        if name not in {'index.html', 'dashboard.css', 'dashboard.js', 'favicon.svg'}:
            raise tornado.web.HTTPError(404)
        path = ROOT / 'dashboard_static' / name
        self.set_header('Content-Type', {'html': 'text/html', 'css': 'text/css', 'js': 'application/javascript', 'svg': 'image/svg+xml'}[path.suffix[1:]] + '; charset=utf-8')
        self.finish(path.read_bytes())


class NotFound(Base):
    def get(self):
        raise tornado.web.HTTPError(404)

    def post(self):
        raise tornado.web.HTTPError(404)


def make_application(state):
    return tornado.web.Application([
        (r'/ops/api/health', Health), (r'/ops/api/session', Session),
        (r'/ops/api/summary', Summary), (r'/ops/api/apps', Apps),
        (r'/ops/api/logs', Logs), (r'/ops/api/schedules', Schedules),
        (r'/ops/api/db/status', DBStatus), (r'/ops/api/db', DBMetadata),
        (r'/ops/api/db/documents', DBDocuments),
        (r'/ops/api/notification-tests/preview', NotificationPreview),
        (r'/ops/api/notification-tests/send', NotificationSend),
        (r'/ops/api/notification-tests/jobs/([A-Za-z0-9_-]{32})', NotificationJob),
        (r'/ops/', Assets), (r'/ops/assets/(dashboard\.(?:css|js))', Assets),
        (r'/ops/assets/(favicon\.svg)', Assets),
        (r'/ops(?:/.*)?', NotFound),
    ], state=state, cookie_secret=state.config.cookie_secret,
       log_function=lambda handler: None, compress_response=False, debug=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--address', default='127.0.0.1', choices=['127.0.0.1'])
    parser.add_argument('--port', type=int, default=64800)
    args = parser.parse_args()
    if socket.gethostname().split('.')[0] != 'WebLink11':
        raise DashboardError('unexpected_server_identity')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    state = State(Config.from_env())
    server = tornado.httpserver.HTTPServer(make_application(state), xheaders=False,
                                          max_body_size=16384, max_buffer_size=32768,
                                          idle_connection_timeout=30, body_timeout=10)
    server.listen(args.port, address=args.address)
    try:
        tornado.ioloop.IOLoop.current().start()
    finally:
        server.stop()
        state.close()


if __name__ == '__main__':
    main()
