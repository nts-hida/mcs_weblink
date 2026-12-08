#!/usr/bin/python3 -I
"""Root-owned, isolated, read-only helper. No app imports or shell execution.

Install this single self-contained file as /usr/local/sbin/weblink-dashboard-admin.
There is deliberately no service-control or file-path API, even for root callers.
"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

UNITS = {'weblink': 'weblink.service', 'nginx': 'nginx.service',
         'crond': 'crond.service', 'dashboard': 'weblink-ops-dashboard.service'}
PROPERTIES = ['Id', 'LoadState', 'ActiveState', 'SubState', 'UnitFileState', 'MainPID',
              'ExecMainStartTimestamp', 'ExecMainExitTimestamp', 'ExecMainStatus',
              'NRestarts', 'MemoryCurrent', 'ActiveEnterTimestamp', 'ControlGroup']
MAX_BYTES = 262144
JST = dt.timezone(dt.timedelta(hours=9), 'JST')


class Refused(Exception):
    pass


def command(args, timeout=3, maximum=MAX_BYTES):
    """Bound both bytes and wall time before any stdout enters Python JSON."""
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               env={'PATH': '/usr/bin:/usr/sbin:/bin:/sbin', 'LC_ALL': 'C'},
                               start_new_session=True)
    data, truncated = bytearray(), False
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Refused('command_timeout')
            if not selector.select(remaining):
                raise Refused('command_timeout')
            part = os.read(process.stdout.fileno(), 8192)
            if not part:
                break
            data.extend(part[:maximum - len(data)])
            if len(data) >= maximum:
                truncated = True
                break
        if truncated:
            os.killpg(process.pid, signal.SIGKILL)
        code = process.wait(timeout=max(.1, deadline - time.monotonic()))
        if code not in {0, 1} and not truncated:
            raise Refused('command_failed')
        return data.decode('utf-8', errors='replace'), code, truncated
    except (OSError, subprocess.SubprocessError):
        raise Refused('command_failed') from None
    finally:
        selector.close()
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=1)
        process.stdout.close()


def fixed_file(path, maximum=65536):
    """No symlink following, nonregular files or caller-writable settings."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise Refused('untrusted_file')
        with os.fdopen(descriptor, 'rb', closefd=False) as handle:
            content = handle.read(maximum + 1)
        if len(content) > maximum:
            raise Refused('file_limit')
        return content.decode('utf-8', errors='strict')
    finally:
        os.close(descriptor)


def scalar_settings(text, allowed):
    """Subset of EnvironmentFile syntax; never evaluate or source shell text.

Unknown/multiline/duplicate values fail closed. Only selected safe scalars are
returned; the complete business environment is never sent to the dashboard.
"""
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith(('#', ';')) or '=' not in line:
            continue
        key, raw = line.split('=', 1)
        key, raw = key.strip(), raw.strip()
        if key not in allowed:
            continue
        if key in found:
            found[key] = None
            continue
        if re.fullmatch(r'[A-Za-z0-9_./:-]+', raw):
            found[key] = raw
        elif len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
            inner = raw[1:-1]
            found[key] = inner if '\\' not in inner and '\n' not in inner and raw[0] not in inner else None
        else:
            found[key] = None
    return found


def delivery_state(text):
    value = scalar_settings(text, {'WEBLINK_ENABLE_DELIVERY'}).get('WEBLINK_ENABLE_DELIVERY')
    return {'0': False, '1': True}.get(value)


def deployment_sha(path):
    try:
        data = json.loads(fixed_file(path))
        value = data.get('commit')
        return value if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value) else None
    except (OSError, ValueError, Refused):
        return None


def integer(value):
    try:
        number = int(value)
        return number if 0 <= number < 2 ** 63 else None
    except (TypeError, ValueError):
        return None


def processes(cgroup):
    if not isinstance(cgroup, str) or not re.fullmatch(r'/[A-Za-z0-9_./@\\\-]+', cgroup) or '..' in cgroup.split('/'):
        return None
    try:
        path = (Path('/sys/fs/cgroup') / cgroup.lstrip('/') / 'cgroup.procs').resolve()
        if not path.is_relative_to('/sys/fs/cgroup'):
            return None
        pids = path.read_text().splitlines()
        output = []
        for entry in pids[:256]:
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                raw = Path(f'/proc/{pid}/stat').read_text()
                end = raw.rfind(')')
                output.append({'pid': pid, 'ppid': int(raw[end + 2:].split()[1]),
                               'comm': re.sub(r'[^A-Za-z0-9_.-]', '?', raw[raw.index('(') + 1:end])[:40]})
            except (OSError, ValueError, IndexError):
                continue  # Process exited during the read; no command line lookup.
        return {'count': len(pids), 'processes': output, 'truncated': len(pids) > 256}
    except OSError:
        return None


def apps():
    text, code, truncated = command(['/usr/bin/systemctl', 'show', *UNITS.values(),
                                     '--no-pager', '--property=' + ','.join(PROPERTIES)])
    if truncated:
        raise Refused('service_output_limit')
    blocks = {}
    for block in text.strip().split('\n\n'):
        values = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if values.get('Id') in UNITS.values():
            blocks[values['Id']] = values
    output = []
    for alias, unit in UNITS.items():
        values = blocks.get(unit)
        if not values:
            output.append({'id': alias, 'unit': unit, 'available': False, 'error': 'status_unavailable'})
            continue
        entry = {'id': alias, 'unit': unit, 'available': True}
        for name in PROPERTIES:
            if name in {'Id', 'ControlGroup'}:
                continue
            entry[name] = integer(values.get(name)) if name in {'MainPID', 'ExecMainStatus', 'NRestarts', 'MemoryCurrent'} else values.get(name) or None
        entry['cgroup'] = processes(values.get('ControlGroup')) if values.get('ControlGroup') else None
        entry['configured_workers'] = None
        if alias == 'weblink':
            try:
                definition = fixed_file('/etc/systemd/system/weblink.service')
                match = re.search(r'(?m)^ExecStart=[^\n]*\s--workers=([1-9][0-9]?)\s*$', definition)
                entry['configured_workers'] = int(match[1]) if match else None
            except (OSError, Refused, UnicodeError):
                pass
        output.append(entry)
    return {'services': output, 'control_enabled': False}


def safe_log_message(value):
    # Free text cannot reliably be stripped of unlabelled names/addresses or
    # private tokens. Only known whole messages are exposed in this first release.
    # All other journal records retain timestamp/priority, with the body hidden.
    if not isinstance(value, str):
        return '[本文非表示]', True
    cleaned = re.sub(r'^\d{4}-\d\d-\d\d[ T][0-9:.,+Z-]+\s+(?:INFO|WARNING|ERROR)\s+', '', value)
    safe = {'認証OK', 'Notification operation failed', 'SMS provider request failed',
            'use_sandbox=Falseで送信します', 'use_sandbox=Trueで再送信します',
            'HTTP/2 PROD ====> OK', 'HTTP/2 DEV ====> OK'}
    if cleaned in safe:
        return cleaned, False
    if re.fullmatch(r'(?:Starting|Started|Stopping|Stopped) (?:WebLink outbound notification gateway|WebLink operations dashboard|The nginx HTTP and reverse proxy server|Command Scheduler)\.?', cleaned):
        return cleaned, False
    if re.fullmatch(r'(?:weblink|nginx|crond|weblink-ops-dashboard)\.service: (?:Deactivated successfully\.|Failed with result \'[a-z-]+\'\.|Main process exited, code=exited, status=[0-9]+/[A-Z]+)', cleaned):
        return cleaned, False
    return '[本文非表示: 個人情報保護]', True


def logs(alias, lines):
    if alias not in UNITS or not re.fullmatch(r'[0-9]{1,3}', str(lines)) or not 1 <= int(lines) <= 500:
        raise Refused('log_request_denied')
    text, code, truncated = command(['/usr/bin/journalctl', '--no-pager', '--quiet',
                                     '--output=json', '--unit=' + UNITS[alias], '--lines=' + str(lines)])
    if code:
        raise Refused('journal_unavailable')
    records = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
            message, masked = safe_log_message(entry.get('MESSAGE'))
            timestamp = entry.get('__REALTIME_TIMESTAMP', '')
            timestamp = dt.datetime.fromtimestamp(int(timestamp) / 1_000_000, JST).isoformat() if str(timestamp).isdigit() else None
            records.append({'time': timestamp, 'priority': integer(entry.get('PRIORITY')),
                            'message': message, 'masked': masked})
        except (ValueError, TypeError, OverflowError, AttributeError):
            truncated = True
    return {'unit': alias, 'source': 'journal', 'records': records[-int(lines):],
            'truncated': truncated, 'privacy': 'known_messages_only'}


def safe_crontab(text):
    result = []
    known = {'python', 'python3', 'python3.12', 'bash', 'sh', 'curl', 'wget', 'systemctl', 'run-parts'}
    for line in text.splitlines()[:200]:
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if re.match(r'^[A-Za-z_][A-Za-z0-9_]*\s*=', line):
            result.append({'schedule': '環境設定', 'command': '[値非表示]'})
            continue
        fields = line.split(None, 5)
        if line.startswith('@'):
            pair = line.split(None, 1)
            if len(pair) != 2 or pair[0] not in {'@reboot', '@hourly', '@daily', '@weekly', '@monthly', '@yearly', '@annually', '@midnight'}:
                continue
            schedule, executable = pair[0], pair[1].split()[0]
        elif len(fields) == 6 and all(re.fullmatch(r'[0-9*,/\-]+', field) for field in fields[:5]):
            schedule, executable = ' '.join(fields[:5]), fields[5].split()[0]
        else:
            result.append({'schedule': '[非表示]', 'command': '[内容非表示]'})
            continue
        basename = Path(executable).name
        result.append({'schedule': schedule, 'command': (basename if basename in known else '[実行ファイル非表示]') + ' [引数非表示]'})
    return result


def schedules():
    users = []
    for user in ['root', 'mcsuser']:
        try:
            text, code, truncated = command(['/usr/bin/crontab', '-l', '-u', user], maximum=65536, timeout=1)
            # crontab exit 1 can mean absence or an error. Confirm absence from
            # the fixed spool entry rather than treating every failure as empty.
            absent = code == 1 and not Path('/var/spool/cron', user).exists()
            users.append({'user': user, 'state': 'absent' if absent else 'available' if code == 0 else 'unavailable',
                          'entries': safe_crontab(text) if code == 0 else [], 'truncated': truncated})
        except Refused:
            users.append({'user': user, 'state': 'unavailable', 'entries': []})
    try:
        text, code, truncated = command(['/usr/bin/systemctl', 'list-timers', '--all', '--no-pager', '--output=json'], timeout=1)
        if code or truncated:
            raise Refused('timer_unavailable')
        timers = []
        raw_timers = json.loads(text)
        for item in raw_timers[:100]:
            unit = item.get('unit', '')
            if re.fullmatch(r'[A-Za-z0-9_.@-]{1,120}\.timer', unit):
                timers.append({'unit': unit, 'next': timer_timestamp(item.get('next')),
                               'last': timer_timestamp(item.get('last'))})
        # Explicitly query enabled/active states for only the timers just found.
        states = {}
        if timers:
            output, status, cut = command(['/usr/bin/systemctl', 'show', *(item['unit'] for item in timers),
                                           '--property=Id,ActiveState,UnitFileState', '--no-pager'], timeout=1)
            if not cut:
                for block in output.strip().split('\n\n'):
                    row = dict(x.split('=', 1) for x in block.splitlines() if '=' in x)
                    states[row.get('Id')] = row
        for timer in timers:
            row = states.get(timer['unit'], {})
            timer.update(active=row.get('ActiveState'), enabled=row.get('UnitFileState'))
        timer_result = {'state': 'available', 'timers': timers, 'truncated': len(raw_timers) > 100}
    except (Refused, ValueError, TypeError):
        timer_result = {'state': 'unavailable', 'timers': []}
    return {'crontabs': users, **timer_result, 'editable': False}


def timer_timestamp(value):
    # systemd JSON timestamps are microseconds since the epoch; zero is unset.
    try:
        number = int(value)
        if number <= 0 or number >= 2 ** 63:
            return None
        return dt.datetime.fromtimestamp(number / 1_000_000, JST).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def summary():
    result = {'hostname': socket.gethostname(), 'load': None, 'memory': None, 'disk': None,
              'uptime_seconds': None, 'chrony': {'state': 'unknown'}, 'delivery_enabled': None,
              'business_commit': deployment_sha('/var/lib/weblink/deploy/current.json') or deployment_sha('/var/lib/weblink/deploy/bootstrap-manifest.json'),
              'dashboard_commit': deployment_sha('/var/lib/weblink-dashboard/deploy/current.json')}
    try:
        result['load'] = list(os.getloadavg())
        memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
        total = int(memory['MemTotal'].split()[0]) * 1024
        available = int(memory['MemAvailable'].split()[0]) * 1024
        result['memory'] = {'total': total, 'used': total - available}
        disk = os.statvfs('/')
        result['disk'] = {'total': disk.f_blocks * disk.f_frsize,
                          'used': (disk.f_blocks - disk.f_bfree) * disk.f_frsize}
        result['uptime_seconds'] = float(Path('/proc/uptime').read_text().split()[0])
    except (OSError, ValueError, KeyError):
        pass
    try:
        text = fixed_file('/etc/weblink/weblink.env')
        result['delivery_enabled'] = delivery_state(text)
        names = scalar_settings(text, {'APNS_APP_TEAM_ID', 'APNS_APP_KEY_ID', 'APNS_APP_BUNDLE_ID',
                                      'APNS_APP_KEY_FILE', 'APNS_OA_TEAM_ID', 'APNS_OA_KEY_ID',
                                      'APNS_OA_BUNDLE_ID', 'APNS_OA_KEY_FILE', 'KARADEN_API_URL',
                                      'KARADEN_PUSH_ACCESS_KEY', 'KARADEN_SECURITY_CODE', 'FIREBASE_SERVER_KEY'})
        result['providers'] = {
            'APNs': {'configured': all(names.get('APNS_' + kind + '_' + key) for kind in ['OA', 'APP'] for key in ['TEAM_ID', 'KEY_ID', 'BUNDLE_ID', 'KEY_FILE']), 'connectivity': 'unknown', 'accepted': 'unknown', 'delivered': 'unknown'},
            'SMS': {'configured': all(names.get(key) for key in ['KARADEN_API_URL', 'KARADEN_PUSH_ACCESS_KEY', 'KARADEN_SECURITY_CODE']), 'connectivity': 'unknown', 'accepted': 'unknown', 'delivered': 'unknown'},
            'FCM': {'configured': bool(names.get('FIREBASE_SERVER_KEY')), 'connectivity': 'unknown', 'accepted': 'unknown', 'delivered': 'unknown', 'http_v1': 'unverified'},
        }
        for value in result['providers'].values():
            value['configured'] = bool(value['configured'])
            value['last_verified_at'] = None
    except (OSError, Refused, UnicodeError):
        result['providers'] = {name: {'configured': None, 'connectivity': 'unknown', 'accepted': 'unknown', 'delivered': 'unknown'} for name in ['APNs', 'SMS', 'FCM']}
    try:
        tracking, code, _ = command(['/usr/bin/chronyc', '-n', 'tracking'], timeout=1)
        result['chrony'] = {'state': 'synchronized' if code == 0 and re.search(r'Leap status\s*:\s*Normal', tracking) else 'unknown'}
    except Refused:
        pass
    ports = {str(port): {'configured': '127.0.0.1:' + str(port), 'listening': None, 'addresses': []}
             for port in [59100, 64800, 8080]}
    try:
        text, code, _ = command(['/usr/sbin/ss', '-H', '-lnt'], timeout=1)
        if code == 0:
            for value in ports.values():
                value['listening'] = False
            for line in text.splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    address = parts[3]
                    port = address.rsplit(':', 1)[-1]
                    if port in ports:
                        ports[port]['listening'] = True
                        ports[port]['addresses'].append(address[:80])
    except Refused:
        pass
    result['ports'] = ports
    # GET only, fixed loopback target, bounded body; never call POST /out_bound.
    result['business_http'] = {'state': 'unavailable', 'meaning': 'fixed_response_only'}
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open('http://127.0.0.1:59100/out_bound', timeout=.4) as response:
            body = response.read(1024)
            result['business_http'] = {'state': 'responding' if response.status == 200 and body == b"I don't have get scheme." else 'unexpected', 'meaning': 'fixed_response_only'}
    except (OSError, urllib.error.URLError):
        pass
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def dispatch(args):
    if args == ['summary']:
        return summary()
    if args == ['apps']:
        return apps()
    if args == ['schedules']:
        return schedules()
    if len(args) == 3 and args[0] == 'logs':
        return logs(args[1], args[2])
    raise Refused('operation_denied')


def main(args):
    try:
        if os.geteuid() != 0 or socket.gethostname().split('.')[0] != 'WebLink11':
            raise Refused('unexpected_execution_context')
        data = dispatch(args)
        body = json.dumps({'ok': True, 'data': data}, ensure_ascii=False, allow_nan=False).encode()
        if len(body) > 384 * 1024:
            raise Refused('response_limit')
        sys.stdout.buffer.write(body)
        return 0
    except (Refused, OSError, ValueError, TypeError):
        print(json.dumps({'ok': False, 'error': 'reader_refused'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
