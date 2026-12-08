"""Small structural guard for CI; run gitleaks separately for secret detection."""
import ast
from pathlib import Path
import re
import subprocess

root = Path(__file__).resolve().parents[1]
files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=root).split(b'\0')
for entry in files:
    if not entry:
        continue
    relative = Path(entry.decode())
    path = root / relative
    if any(part in {'.private', 'credentials', '.venv', 'venv', 'python_applogs'} for part in relative.parts):
        raise SystemExit(f'Private/runtime path tracked: {relative}')
    if path.suffix.lower() in {'.p8', '.pem', '.p12', '.key', '.xlsx', '.log'}:
        raise SystemExit(f'Private/runtime file tracked: {relative}')
    if (path.name == '.env' or path.suffix == '.env') and path.name != '.env.example':
        raise SystemExit(f'Runtime environment tracked: {relative}')
    if re.search(rb'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----', path.read_bytes()):
        raise SystemExit(f'Private key material tracked: {relative}')
    if path.suffix == '.py':
        ast.parse(path.read_text(), filename=str(relative))
lock = (root / 'requirements.lock').read_text().splitlines()
for requirement in ['tornado==6.6', 'pymongo==4.19.0', 'requests==2.34.2']:
    if requirement not in lock:
        raise SystemExit('Missing required baseline dependency: ' + requirement)
print('Repository structure, Python syntax and baseline dependency pins: OK')
