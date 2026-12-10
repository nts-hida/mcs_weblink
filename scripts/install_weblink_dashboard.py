#!/usr/bin/python3 -I
"""Install a reviewed GitHub checkout, without starting/reloading any service.

Business env/keys/cron are never deployment inputs. The fixed test sender uses
the existing notification tool as the unprivileged business user. Run acceptance
procedure before enabling this dashboard; configuration failures are rolled back.
"""
import argparse
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

CODE = ['ops_dashboard.py', 'dashboard_core.py', 'notification_dashboard.py', 'dashboard_static/index.html',
        'dashboard_static/dashboard.css', 'dashboard_static/dashboard.js', 'dashboard_static/favicon.svg']
STAGE_SERVER = Path('/etc/nginx/conf.d/weblink-stage.conf')
LOCATION = Path('/etc/nginx/weblink-ops-location.conf')
ENV = Path('/etc/weblink-dashboard/dashboard.env')
SERVICE = Path('/etc/systemd/system/weblink-ops-dashboard.service')
SUDOERS = Path('/etc/sudoers.d/weblink-dashboard')
HELPER = Path('/usr/local/sbin/weblink-dashboard-admin')
BASIC = Path('/etc/nginx/.htpasswd_weblink_ops')
DEPLOY = Path('/var/lib/weblink-dashboard/deploy')


class InstallError(Exception):
    pass


def run(args, *, input=None, timeout=30):
    result = subprocess.run(args, input=input, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout, check=False,
                            env={'PATH': '/usr/bin:/usr/sbin:/bin:/sbin', 'LANG': 'C.UTF-8'})
    if result.returncode:
        # Do not include stderr, argv values or environment contents in reports.
        raise InstallError('preflight_or_validation_failed: ' + Path(args[0]).name)
    return result.stdout.decode().strip()


def fingerprint(path):
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        data = ('link:' + os.readlink(path)).encode()
    elif stat.S_ISREG(info.st_mode):
        data = path.read_bytes()
    else:
        raise InstallError('unexpected_target_type')
    return hashlib.sha256(data).hexdigest(), info.st_mode, info.st_uid, info.st_gid


class Changes:
    """Restore only files still matching our write, avoiding concurrent edits."""
    def __init__(self, backup):
        self.backup = backup
        backup.mkdir(parents=True, mode=0o700, exist_ok=False)
        backup.chmod(0o700)
        self.items = []

    def write(self, path, content=None, *, mode=0o644, uid=0, gid=0, link=None):
        before = fingerprint(path)
        old = None
        if before:
            old = ('link', os.readlink(path)) if path.is_symlink() else ('file', path.read_bytes())
            saved = self.backup / str(len(self.items))
            saved.write_bytes(str(old[1]).encode() if old[0] == 'link' else old[1])
            saved.chmod(0o600)
        self.items.append({'path': path, 'before': before, 'old': old, 'after': None})
        if fingerprint(path) != before:
            raise InstallError('configuration_changed_concurrently')
        temporary = path.with_name(path.name + '.ops-' + secrets.token_hex(6))
        try:
            if link is not None:
                temporary.symlink_to(link)
                os.lchown(temporary, uid, gid)
            else:
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(content)
                    os.fchmod(handle.fileno(), mode)
                    os.fchown(handle.fileno(), uid, gid)
            os.replace(temporary, path)
            self.items[-1]['after'] = fingerprint(path)
        finally:
            if temporary.exists() or temporary.is_symlink():
                temporary.unlink()
        self.persist()

    def persist(self):
        output = [{'path': str(x['path']), 'before': x['before'], 'after': x['after'],
                   'backup': str(i) if x['old'] else None,
                   'old_kind': x['old'][0] if x['old'] else None} for i, x in enumerate(self.items)]
        path = self.backup / 'manifest.json'
        path.write_text(json.dumps(output, indent=2) + '\n')
        path.chmod(0o600)

    def rollback(self):
        conflicts = []
        for item in reversed(self.items):
            path = item['path']
            if item['after'] is None:
                continue
            if fingerprint(path) != item['after']:
                conflicts.append(str(path))
                continue
            if item['old'] is None:
                path.unlink()
            elif item['old'][0] == 'link':
                path.unlink()
                path.symlink_to(item['old'][1])
                os.lchown(path, item['before'][2], item['before'][3])
            else:
                temp = path.with_name(path.name + '.restore-' + secrets.token_hex(6))
                temp.write_bytes(item['old'][1])
                temp.chmod(stat.S_IMODE(item['before'][1]))
                os.chown(temp, item['before'][2], item['before'][3])
                os.replace(temp, path)
        if conflicts:
            raise InstallError('rollback_conflict_requires_review')


def insert_include(text):
    include = 'include /etc/nginx/weblink-ops-location.conf;'
    active = '\n'.join(line.split('#', 1)[0] for line in text.splitlines())
    if (not re.fullmatch(r'\s*server\s*\{[\s\S]*\}\s*', active) or
            len(re.findall(r'\bserver\s*\{', active)) != 1 or
            len(re.findall(r'\blisten\b[^;]*;', active)) != 1 or
            len(re.findall(r'\blisten\s+127\.0\.0\.1:8080\s*;', active)) != 1):
        raise InstallError('unexpected_nginx_server_block')
    count = len(re.findall(r'\binclude\s+/etc/nginx/weblink-ops-location\.conf\s*;', active))
    if count > 1:
        raise InstallError('duplicate_nginx_include')
    if count == 1:
        return text
    position = text.rfind('}')
    return text[:position] + '    ' + include + '\n' + text[position:]


def verify_target(host, addresses):
    if socket.gethostname().split('.')[0] != host or host != 'WebLink11' or len(addresses) != 2:
        raise InstallError('unexpected_target')
    result = json.loads(run(['/usr/sbin/ip', '-j', '-4', 'addr']))
    actual = {a['local'] for interface in result for a in interface.get('addr_info', [])}
    if not set(addresses) <= actual or len(set(addresses)) != 2:
        raise InstallError('unexpected_target_addresses')


def verify_source(source, ref):
    trusted_parents(source / '.source-boundary-check')
    if not re.fullmatch(r'[0-9a-f]{40}', ref):
        raise InstallError('full_commit_required')
    if run(['/usr/bin/git', '-C', str(source), 'rev-parse', 'HEAD']) != ref:
        raise InstallError('checkout_commit_mismatch')
    if run(['/usr/bin/git', '-C', str(source), 'status', '--porcelain']):
        raise InstallError('checkout_not_clean')
    remote = run(['/usr/bin/git', '-C', str(source), 'remote', 'get-url', 'origin'])
    # Approved server-side clone must have a GitHub origin. No local-copy escape.
    if remote.startswith('git@github.com:'):
        valid = True
    else:
        url = urlsplit(remote)
        valid = url.scheme in {'https', 'ssh'} and url.hostname == 'github.com' and not url.password
    if not valid:
        raise InstallError('github_origin_required')
    run(['/usr/bin/git', '-C', str(source), 'merge-base', '--is-ancestor', ref, 'origin/main'])
    for relative in CODE + ['dashboard/requirements.lock', 'dashboard/dashboard.env.example',
                            'dashboard/weblink-ops-dashboard.service', 'dashboard/weblink-ops-location.conf',
                            'dashboard/weblink-dashboard.sudoers', 'scripts/weblink_dashboard_admin.py',
                            'scripts/dashboard_notification_request.py', 'notification_test_tool.py', 'merchant_targets.py', 'apns_client.py']:
        file = source / relative
        if file.is_symlink() or not file.is_file():
            raise InstallError('invalid_source_file')
        if not file.resolve().is_relative_to(source.resolve()):
            raise InstallError('source_path_escape')
        info = file.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise InstallError('source_must_be_root_owned')


def trusted_parents(path):
    for parent in [path.parent, *path.parent.parents]:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise InstallError('writable_target_parent')


def validate_existing_environment(text):
    import shlex
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if '=' not in line:
            raise InstallError('unsupported_environment_format')
        key, raw = line.split('=', 1)
        if key in values or not re.fullmatch(r'WEBLINK_DASHBOARD_[A-Z_]+', key):
            raise InstallError('invalid_environment_setting')
        try:
            parts = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            raise InstallError('unsupported_environment_format') from None
        values[key] = ' '.join(parts)
    if (len(values.get('WEBLINK_DASHBOARD_COOKIE_SECRET', '')) < 32 or
            values.get('WEBLINK_DASHBOARD_CONTROL_ENABLED', 'false') != 'false' or
            values.get('WEBLINK_DASHBOARD_PEERS', '') or
            values.get('WEBLINK_DASHBOARD_ALLOW_INSECURE_PEERS', 'false') != 'false'):
        raise InstallError('unsafe_existing_dashboard_settings')
    return values


def business_snapshot():
    """Read-only comparison; never restore these files as part of rollback."""
    status = run(['/usr/bin/systemctl', 'show', 'weblink.service',
                  '--property=ActiveState,SubState,MainPID,UnitFileState'])
    paths = [Path('/etc/weblink/weblink.env'), Path('/etc/systemd/system/weblink.service'),
             Path('/etc/crontab'), Path('/var/spool/cron/root'), Path('/var/spool/cron/mcsuser')]
    paths += sorted(Path('/etc/cron.d').glob('*'))
    hashes = {}
    for path in paths:
        if not path.exists():
            hashes[str(path)] = None
        elif path.is_file():
            if path.stat().st_size > 1024 * 1024:
                raise InstallError('business_snapshot_file_limit')
            hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            raise InstallError('unexpected_business_configuration_type')
    return {'service': status, 'sha256': hashes}


def install(args):
    if os.geteuid() != 0:
        raise InstallError('root_required')
    verify_target(args.expected_host, args.expected_address)
    release = Path('/etc/os-release').read_text()
    if not re.search(r'(?m)^ID=["\']?almalinux["\']?$', release) or not re.search(r'(?m)^VERSION_ID=["\']?10\.2["\']?$', release):
        raise InstallError('expected_almalinux_10_2')
    verify_source(args.source, args.ref)
    for executable in ['/usr/bin/python3.12', '/usr/bin/sudo', '/usr/sbin/visudo',
                       '/usr/sbin/nginx', '/usr/bin/openssl', '/usr/bin/systemctl']:
        if not Path(executable).is_file():
            raise InstallError('missing_install_prerequisite')
    # A running Dashboard must be managed as a separate maintenance operation.
    status = subprocess.run(['/usr/bin/systemctl', 'is-active', 'weblink-ops-dashboard.service'], capture_output=True)
    if status.stdout.strip() in {b'active', b'activating', b'deactivating'}:
        raise InstallError('dashboard_must_be_inactive')
    before = business_snapshot()
    template = STAGE_SERVER.read_text()
    nginx = insert_include(template)
    if args.check_only:
        print('Target, reviewed GitHub checkout and loopback nginx shape: OK; no files changed.')
        return
    run(['/usr/bin/getent', 'group', 'nginx'])
    try:
        grp.getgrnam('weblink-dashboard')
    except KeyError:
        run(['/usr/sbin/groupadd', '--system', 'weblink-dashboard'])
    try:
        user = pwd.getpwnam('weblink-dashboard')
    except KeyError:
        run(['/usr/sbin/useradd', '--system', '--gid', 'weblink-dashboard', '--no-create-home',
             '--home-dir', '/nonexistent', '--shell', '/sbin/nologin', 'weblink-dashboard'])
        user = pwd.getpwnam('weblink-dashboard')
    groups = run(['/usr/bin/id', '-nG', 'weblink-dashboard']).split()
    if (user.pw_uid == 0 or user.pw_shell not in {'/sbin/nologin', '/usr/sbin/nologin'} or
            set(groups) != {'weblink-dashboard'}):
        raise InstallError('unsafe_dashboard_account')
    gid = grp.getgrnam('weblink-dashboard').gr_gid
    nginx_gid = grp.getgrnam('nginx').gr_gid
    Path('/run/sudo').mkdir(mode=0o711, exist_ok=True)
    trusted_parents(Path('/run/sudo') / '.boundary-check')
    for directory, group, mode in [(Path('/etc/weblink-dashboard'), gid, 0o750),
                                    (DEPLOY, gid, 0o750),
                                    (Path('/var/lib/weblink-dashboard/config-backups'), 0, 0o700),
                                    (Path('/opt/weblink/dashboard-releases'), gid, 0o750),
                                    (Path('/opt/weblink/dashboard-venv-releases'), gid, 0o750)]:
        directory.mkdir(parents=True, exist_ok=True, mode=mode)
        if directory.is_symlink() or directory.stat().st_uid != 0 or directory.stat().st_mode & 0o022:
            raise InstallError('unsafe_target_directory')
        os.chown(directory, 0, group)
        directory.chmod(mode)
    targets = [ENV, SERVICE, SUDOERS, HELPER, BASIC, LOCATION, STAGE_SERVER,
               DEPLOY / 'current.json', Path('/opt/weblink/dashboard'), Path('/opt/weblink/dashboard-venv')]
    for path in targets:
        trusted_parents(path)
        if path.exists() and not path.is_symlink():
            info = path.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise InstallError('untrusted_existing_target')
    if ENV.exists():
        validate_existing_environment(ENV.read_text())
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3)
    changes = Changes(Path('/var/lib/weblink-dashboard/config-backups') / stamp)
    snapshot = changes.backup / 'business-before-hashes.json'
    snapshot.write_text(json.dumps(before, indent=2) + '\n')
    snapshot.chmod(0o600)
    # Snapshot the config files before creating release directories or packages.
    # Versioned, root-owned code/venv releases are retained on any failure.
    code = Path('/opt/weblink/dashboard-releases') / args.ref
    venv = Path('/opt/weblink/dashboard-venv-releases') / args.ref
    try:
        if code.exists() or venv.exists():
            raise InstallError('release_exists_select_new_commit')
        code.mkdir(mode=0o750)
        for relative in CODE:
            target = code / relative
            target.parent.mkdir(exist_ok=True, parents=True, mode=0o750)
            shutil.copyfile(args.source / relative, target)
        shutil.copyfile(args.source / 'dashboard/requirements.lock', code / 'requirements.lock')
        run(['/usr/bin/python3.12', '-m', 'venv', str(venv)], timeout=60)
        run([str(venv / 'bin/python'), '-m', 'pip', 'install', '--only-binary=:all:', '-r',
             str(code / 'requirements.lock')], timeout=180)
        run([str(venv / 'bin/python'), '-m', 'pip', 'check'])
        for parent in [code, venv]:
            for path in [parent, *parent.rglob('*')]:
                if not path.is_symlink():
                    os.chown(path, 0, gid)
                    path.chmod(0o750 if path.is_dir() or path.stat().st_mode & 0o111 else 0o640)
        changes.write(Path('/opt/weblink/dashboard'), link=str(code), gid=gid)
        changes.write(Path('/opt/weblink/dashboard-venv'), link=str(venv), gid=gid)
        if not ENV.exists():
            secret = secrets.token_urlsafe(48)
            content = (args.source / 'dashboard/dashboard.env.example').read_text().replace(
                'REPLACE_WITH_RANDOM_SECRET_AT_LEAST_32_CHARACTERS', secret)
            changes.write(ENV, content.encode(), mode=0o640, gid=gid)
        else:
            changes.write(ENV, ENV.read_bytes(), mode=0o640, gid=gid)
        if not BASIC.exists():
            password = secrets.token_urlsafe(24)
            hashed = run(['/usr/bin/openssl', 'passwd', '-6', '-stdin'], input=(password + '\n').encode())
            changes.write(BASIC, (args.basic_user + ':' + hashed + '\n').encode(), mode=0o640, gid=nginx_gid)
            credentials = Path('/etc/weblink-dashboard/bootstrap-basic-credentials.json')
            if credentials.exists():
                raise InstallError('unexpected_existing_bootstrap_credentials')
            changes.write(credentials, json.dumps({'user': args.basic_user, 'password': password}).encode(), mode=0o600)
        else:
            changes.write(BASIC, BASIC.read_bytes(), mode=0o640, gid=nginx_gid)
        run(['/usr/sbin/runuser', '-u', 'nginx', '--', '/usr/bin/test', '-r', str(BASIC)])
        changes.write(SERVICE, (args.source / 'dashboard/weblink-ops-dashboard.service').read_bytes())
        sender_dir = Path('/opt/weblink/notification-tools')
        sender_gid = grp.getgrnam('weblink').gr_gid
        sender_dir.mkdir(mode=0o750, exist_ok=True)
        trusted_parents(sender_dir / '.boundary-check')
        if sender_dir.is_symlink():
            raise InstallError('unsafe_sender_directory')
        os.chown(sender_dir, 0, sender_gid)
        sender_dir.chmod(0o750)
        for relative in ['notification_test_tool.py', 'merchant_targets.py', 'apns_client.py', 'scripts/dashboard_notification_request.py']:
            changes.write(sender_dir / Path(relative).name, (args.source / relative).read_bytes(), mode=0o640, gid=sender_gid)
        changes.write(SUDOERS, (args.source / 'dashboard/weblink-dashboard.sudoers').read_bytes(), mode=0o440)
        changes.write(HELPER, (args.source / 'scripts/weblink_dashboard_admin.py').read_bytes(), mode=0o755)
        changes.write(LOCATION, (args.source / 'dashboard/weblink-ops-location.conf').read_bytes())
        changes.write(STAGE_SERVER, nginx.encode())
        run(['/usr/sbin/visudo', '-cf', str(SUDOERS)])
        run(['/usr/bin/systemd-analyze', 'verify', str(SERVICE)])
        run(['/usr/sbin/nginx', '-t'])
        run(['/usr/bin/systemctl', 'daemon-reload'])
        # Prove the chosen sandbox/sudo combination separately after start, but
        # first confirm exact read-only sudo and file permissions as this user.
        run(['/usr/sbin/runuser', '-u', 'weblink-dashboard', '--', '/usr/bin/sudo', '-n', str(HELPER), 'apps'])
        for private in ['/etc/weblink/weblink.env', '/etc/weblink/credentials/apns-auth-key.p8',
                        '/var/www/html/WebLinkApp/main.py']:
            check = subprocess.run(['/usr/sbin/runuser', '-u', 'weblink-dashboard', '--',
                                    '/usr/bin/test', '-r', private], capture_output=True)
            if check.returncode == 0:
                raise InstallError('business_file_readable_by_dashboard')
        for protected in [str(HELPER), str(ENV), str(code), str(venv)]:
            check = subprocess.run(['/usr/sbin/runuser', '-u', 'weblink-dashboard', '--',
                                    '/usr/bin/test', '-w', protected], capture_output=True)
            if check.returncode == 0:
                raise InstallError('dashboard_can_modify_protected_files')
        after = business_snapshot()
        if after != before:
            raise InstallError('business_state_or_configuration_changed')
        manifest = {'commit': args.ref, 'installed_at': stamp, 'files': CODE,
                    'backup': str(changes.backup), 'started': False, 'nginx_reloaded': False,
                    'sha256': {p: hashlib.sha256((code / p).read_bytes()).hexdigest() for p in CODE}}
        changes.write(DEPLOY / 'current.json', (json.dumps(manifest, indent=2) + '\n').encode(), mode=0o640, gid=gid)
        print('Installed and validated; Dashboard NOT started, nginx NOT reloaded.')
        print('Configuration backup: ' + str(changes.backup))
        print('New Basic credentials, if generated: /etc/weblink-dashboard/bootstrap-basic-credentials.json (root only).')
    except Exception:
        changes.rollback()
        subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], capture_output=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--ref', required=True)
    parser.add_argument('--expected-host', default='WebLink11')
    parser.add_argument('--expected-address', action='append', required=True)
    parser.add_argument('--basic-user', default='weblink-ops')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,48}', args.basic_user):
        parser.error('invalid Basic username')
    try:
        if os.geteuid() != 0:
            raise InstallError('root_required')
        # Serialize installers without changing business state.
        with open('/run/weblink-dashboard-install.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            install(args)
        return 0
    except InstallError as error:
        print('Dashboard installation refused: ' + str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Dashboard installation refused or failed. Review preflight/configuration and the protected backup; no service reload was requested.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
