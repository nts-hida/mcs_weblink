#!/usr/bin/python3 -I
"""Install only the authorised WebLink application @reboot entries in root's crontab."""
import argparse
import datetime
import os
from pathlib import Path
import socket
import subprocess

BEGIN = '# BEGIN WEBLINK11 APPLICATION STARTUP'
END = '# END WEBLINK11 APPLICATION STARTUP'
BLOCK = (BEGIN + '\n@reboot /usr/bin/systemctl start weblink.service\n'
         '@reboot /usr/bin/systemctl start weblink-ops-dashboard.service\n' + END + '\n')


def merge(current):
    if current.count(BEGIN) != current.count(END) or current.count(BEGIN) > 1:
        raise ValueError('ambiguous_application_cron_block')
    if BEGIN in current:
        start, end = current.index(BEGIN), current.index(END) + len(END)
        if end < len(current) and current[end] == '\n': end += 1
        return current[:start] + BLOCK + current[end:]
    for line in current.splitlines():
        if line.lstrip().startswith('@reboot') and ('WebLinkApp/main.py' in line or 'start weblink.service' in line or 'start weblink-ops-dashboard.service' in line):
            raise ValueError('existing_application_startup_requires_review')
    return current + ('' if not current or current.endswith('\n') else '\n') + BLOCK


def read_current():
    result = subprocess.run(['/usr/bin/crontab', '-l', '-u', 'root'], capture_output=True, text=True)
    if result.returncode == 0: return result.stdout
    if result.returncode == 1 and not Path('/var/spool/cron/root').exists(): return ''
    raise ValueError('root_crontab_unavailable')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname().split('.')[0] != 'WebLink11':
        raise ValueError('expected_root_on_WebLink11')
    old = read_current()
    new = merge(old)
    if args.check_only:
        print('Application-only @reboot block prepared; other cron content preserved; no changes')
        return
    backup = Path('/root') / ('weblink11-cron-startup-' + datetime.datetime.now().strftime('%Y%m%dT%H%M%S'))
    backup.mkdir(mode=0o700)
    for name, data in [('before.crontab', old), ('proposed.crontab', new)]:
        path = backup / name
        path.write_text(data); path.chmod(0o600)
    if read_current() != old:
        raise ValueError('root_crontab_changed_concurrently')
    subprocess.run(['/usr/bin/crontab', '-u', 'root', '-'], input=new, text=True, check=True)
    if read_current() != new:
        raise ValueError('root_crontab_readback_mismatch')
    print('WebLink and Dashboard @reboot entries installed; administrator entries preserved')
    print('Root-only backup: ' + str(backup))


if __name__ == '__main__':
    main()
