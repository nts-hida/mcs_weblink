#!/usr/bin/python3 -I
"""Prepare and syntax-check inactive production nginx files; never activate them.

Run as root on WebLink11. This script does not reload nginx, open a firewall,
start a business application, enable delivery or change a calling WebFront.
"""
import argparse
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import time

PREPARED = Path('/etc/nginx/prepared')
ACTIVE_MAIN = Path('/etc/nginx/nginx.conf')
STATIC = Path('/var/lib/weblink-nginx/static')
SOURCE_STATIC = Path('/var/www/html/WebLinkApp/static')


class PreparationError(Exception):
    pass


def run(args, timeout=15):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, check=False,
                            env={'PATH': '/usr/bin:/usr/sbin:/bin:/sbin', 'LC_ALL': 'C'})
    if result.returncode:
        raise PreparationError('command_failed: ' + Path(args[0]).name)
    return result.stdout.decode()


def digest(path):
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise PreparationError('unexpected_configuration_file')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot():
    paths = [ACTIVE_MAIN, Path('/etc/weblink/weblink.env'),
             Path('/etc/systemd/system/weblink.service'), Path('/var/spool/cron/root'),
             Path('/var/spool/cron/mcsuser'), Path('/etc/crontab')]
    paths += sorted(Path('/etc/nginx/conf.d').glob('*.conf'))
    paths += sorted(Path('/etc/cron.d').glob('*'))
    return {
        'sha256': {str(p): digest(p) for p in paths},
        'services': run(['/usr/bin/systemctl', 'show', 'nginx.service', 'weblink.service',
                         '--property=Id,ActiveState,SubState,MainPID,UnitFileState']),
        'listeners': run(['/usr/sbin/ss', '-H', '-lnt']),
        'firewall': run(['/usr/bin/firewall-cmd', '--list-all']),
        'permanent_firewall': run(['/usr/bin/firewall-cmd', '--permanent', '--list-all']),
    }


def check_main(active, production):
    """Build an alternate full config without altering active includes or PID."""
    directive = 'include /etc/nginx/conf.d/*.conf;'
    if active.count(directive) != 1:
        raise PreparationError('unexpected_active_include_layout')
    if not re.fullmatch(r'/etc/nginx/prepared/[A-Za-z0-9_-]+/weblink-production\.conf', str(production)):
        raise PreparationError('unexpected_prepared_path')
    candidate = active.replace(directive, directive + '\n    include ' + str(production) + ';')
    candidate, count = re.subn(r'(?m)^\s*pid\s+[^;]+;', 'pid /run/nginx-weblink-production-check.pid;', candidate)
    if count != 1:
        raise PreparationError('unexpected_pid_directive')
    return candidate


def safe_static_sources(root):
    if root.is_symlink() or not root.is_dir():
        raise PreparationError('unexpected_static_root')
    output, total = [], 0
    for source in sorted(root.rglob('*')):
        relative = source.relative_to(root)
        if source.is_symlink() or not source.resolve().is_relative_to(root.resolve()):
            raise PreparationError('static_symlink_refused')
        if any(part.startswith('.') for part in relative.parts):
            raise PreparationError('hidden_static_file_refused')
        if source.is_dir():
            continue
        if source.suffix.lower() not in {'.gif', '.png', '.jpg', '.jpeg', '.webp', '.svg', '.ico', '.css', '.js', '.woff', '.woff2', '.ttf'}:
            raise PreparationError('non_asset_static_file_refused')
        if not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
            raise PreparationError('static_file_limit')
        total += source.stat().st_size
        if total > 64 * 1024 * 1024:
            raise PreparationError('static_total_limit')
        output.append((source, relative))
        if len(output) > 1000:
            raise PreparationError('static_count_limit')
    return output


def atomic_write(path, content, mode, gid=0):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise PreparationError('unsafe_target')
    fd, temporary = tempfile.mkstemp(prefix='.prepare-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(content)
            os.fchmod(handle.fileno(), mode)
            os.fchown(handle.fileno(), 0, gid)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def trusted_directory(path, mode=0o750, gid=0):
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    for parent in [path, *path.parents]:
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PreparationError('untrusted_directory')
    os.chown(path, 0, gid)
    path.chmod(mode)


def prepare(args):
    if os.geteuid() != 0 or socket.gethostname().split('.')[0] != 'WebLink11':
        raise PreparationError('unexpected_execution_context')
    addresses = {item['local'] for interface in json.loads(run(['/usr/sbin/ip', '-j', '-4', 'addr']))
                 for item in interface.get('addr_info', [])}
    expected = {str(ipaddress.IPv4Address(value)) for value in args.expected_address}
    if len(expected) != 2 or not expected <= addresses:
        raise PreparationError('unexpected_addresses')
    source = args.source
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 65536:
        raise PreparationError('unexpected_source')
    before = snapshot()
    service_states = [dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
                      for block in before['services'].strip().split('\n\n')]
    if not any(item.get('Id') == 'nginx.service' and item.get('ActiveState') == 'active' for item in service_states):
        raise PreparationError('nginx_not_active')
    # Capture only configuration/metadata in a root-only preparation record.
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    release = source.read_bytes()
    release_id = 'production-' + hashlib.sha256(release).hexdigest()[:12]
    trusted_directory(PREPARED)
    folder = PREPARED / release_id
    trusted_directory(folder)
    backup = Path('/var/lib/weblink-nginx/preparation-backups') / (stamp + '-' + str(os.getpid()))
    trusted_directory(backup, 0o700)
    atomic_write(backup / 'before.json', (json.dumps(before, indent=2) + '\n').encode(), 0o600)
    atomic_write(backup / 'nginx.conf.before', ACTIVE_MAIN.read_bytes(), 0o600)
    production = folder / 'weblink-production.conf'
    candidate = folder / 'nginx-production-check.conf'
    old = {}
    targets = [production, candidate, folder / 'prepared.json']
    for target in targets:
        if target.exists():
            if target.is_symlink() or not target.is_file():
                raise PreparationError('unsafe_existing_prepared_file')
            old[target] = (target.read_bytes(), stat.S_IMODE(target.stat().st_mode))
            atomic_write(backup / target.name, target.read_bytes(), 0o600)
        else:
            old[target] = None
    gid = grp.getgrnam('nginx').gr_gid
    trusted_directory(STATIC.parent, gid=gid)
    trusted_directory(STATIC, gid=gid)
    # Static assets are prepared independently of private business code.
    for origin, relative in safe_static_sources(SOURCE_STATIC):
        target = STATIC / relative
        trusted_directory(target.parent, gid=gid)
        atomic_write(target, origin.read_bytes(), 0o640, gid)
        run(['/usr/sbin/runuser', '-u', 'nginx', '--', '/usr/bin/test', '-r', str(target)])
    try:
        atomic_write(production, release, 0o640)
        atomic_write(candidate, check_main(ACTIVE_MAIN.read_text(), production).encode(), 0o640)
        run(['/usr/sbin/nginx', '-t', '-c', str(candidate)])
        run(['/usr/sbin/nginx', '-t'])
        effective = run(['/usr/sbin/nginx', '-T'])
        if str(production) in effective:
            raise PreparationError('prepared_configuration_is_already_active')
        after = snapshot()
        if after != before:
            raise PreparationError('active_state_changed_during_preparation')
        data = {'prepared_at': stamp, 'production_config': str(production),
                'check_config': str(candidate), 'sha256': hashlib.sha256(release).hexdigest(),
                'source_commit': args.source_commit, 'active': False,
                'nginx_reloaded': False, 'firewall_changed': False,
                'backup': str(backup), 'checks': ['candidate_nginx_t', 'active_nginx_t',
                                                'active_config_excludes_candidate', 'active_state_unchanged']}
        atomic_write(folder / 'prepared.json', (json.dumps(data, indent=2) + '\n').encode(), 0o640)
        print(json.dumps(data, indent=2))
    except Exception:
        # Only inactive candidate files are restored; live files/services are
        # never restoration targets. Prepared static assets remain root-owned.
        for target, previous in old.items():
            if previous is None:
                if target.is_file() and not target.is_symlink():
                    target.unlink()
            else:
                atomic_write(target, previous[0], previous[1])
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--source-commit', required=True)
    parser.add_argument('--expected-address', action='append', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9a-f]{40}', args.source_commit):
        parser.error('a full source commit is required')
    try:
        prepare(args)
    except (PreparationError, OSError, ValueError, subprocess.SubprocessError) as error:
        print('Production nginx preparation refused: ' + (str(error) if isinstance(error, PreparationError) else type(error).__name__))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
