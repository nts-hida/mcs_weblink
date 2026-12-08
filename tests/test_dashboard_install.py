import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('ops_install_test', Path(__file__).resolve().parents[1] / 'scripts/install_weblink_dashboard.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def test_include_once_without_touching_business_location(self):
        original = 'server {\n listen 127.0.0.1:8080;\n location = /out_bound { proxy_pass http://127.0.0.1:59100; }\n}\n'
        changed = installer.insert_include(original)
        self.assertEqual(installer.insert_include(changed), changed)
        self.assertIn('location = /out_bound { proxy_pass http://127.0.0.1:59100; }', changed)
        self.assertEqual(changed.count('include /etc/nginx/weblink-ops-location.conf;'), 1)
        commented = original.replace('server {', '# include /etc/nginx/weblink-ops-location.conf;\nserver {')
        self.assertIn('    include /etc/nginx/weblink-ops-location.conf;\n}', installer.insert_include(commented))
        for wrong in ['server { listen 80; }', 'server { listen 127.0.0.1:8080; listen 80; }',
                      'server {listen 127.0.0.1:8080;} server {listen 81;}', changed + 'include /etc/nginx/weblink-ops-location.conf;']:
            with self.assertRaises(installer.InstallError):
                installer.insert_include(wrong)

    def test_rollback_restores_content_modes_and_new_file_absence(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            old = root / 'existing'; old.write_text('original settings'); old.chmod(0o600)
            new = root / 'new'
            changes = installer.Changes(root / 'backup')
            changes.write(old, b'new settings', uid=os.getuid(), gid=os.getgid())
            changes.write(new, b'new config', uid=os.getuid(), gid=os.getgid())
            # Simulate nginx/visudo validation failure after several writes.
            changes.rollback()
            self.assertEqual(old.read_text(), 'original settings')
            self.assertEqual(old.stat().st_mode & 0o777, 0o600)
            self.assertFalse(new.exists())

    def test_rollback_refuses_to_overwrite_concurrent_edit(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); target = root / 'config'; target.write_text('original')
            changes = installer.Changes(root / 'backup')
            changes.write(target, b'ours', uid=os.getuid(), gid=os.getgid())
            target.write_text('newer external change')
            with self.assertRaises(installer.InstallError):
                changes.rollback()
            self.assertEqual(target.read_text(), 'newer external change')

    def test_existing_secrets_not_evaluated_and_controls_refused(self):
        text = 'WEBLINK_DASHBOARD_COOKIE_SECRET="synthetic-value-012345678901234567890"\nWEBLINK_DASHBOARD_MONGODB_URI="mongodb://example.invalid"\nWEBLINK_DASHBOARD_CONTROL_ENABLED="false"\n'
        values = installer.validate_existing_environment(text)
        self.assertEqual(values['WEBLINK_DASHBOARD_MONGODB_URI'], 'mongodb://example.invalid')
        self.assertEqual(installer.validate_existing_environment(text.replace('mongodb://example.invalid', '$(touch /never)'))['WEBLINK_DASHBOARD_MONGODB_URI'], '$(touch /never)')
        with self.assertRaises(installer.InstallError):
            installer.validate_existing_environment(text.replace('"false"', '"true"'))

    def test_proxy_header_auth_and_no_unprotected_health_location(self):
        nginx = (ROOT / 'dashboard/weblink-ops-location.conf').read_text()
        self.assertIn('location ^~ /ops/', nginx)
        self.assertIn('auth_basic_user_file /etc/nginx/.htpasswd_weblink_ops;', nginx)
        self.assertIn('proxy_set_header X-Remote-User $remote_user;', nginx)
        self.assertNotIn('$http_x_remote_user', nginx)
        self.assertNotIn('auth_basic off', nginx)
        self.assertNotIn('location = /ops/api/health', nginx)
        self.assertIn('return 308 /ops/;', nginx)

    def test_unit_uses_no_business_or_journal_group_and_separate_venv(self):
        unit = (ROOT / 'dashboard/weblink-ops-dashboard.service').read_text()
        self.assertIn('User=weblink-dashboard', unit)
        self.assertIn('/opt/weblink/dashboard-venv/bin/python', unit)
        self.assertNotIn('SupplementaryGroups=', unit)
        self.assertNotIn('/opt/weblink/venv', unit)
        self.assertIn('NoNewPrivileges=false', unit)
        helper = (ROOT / 'scripts/weblink_dashboard_admin.py').read_text()
        self.assertTrue(helper.startswith('#!/usr/bin/python3 -I'))
        self.assertNotIn('import main', helper)
        self.assertNotIn('shell=True', helper)

    def test_dependencies_are_dashboard_only(self):
        lock = (ROOT / 'dashboard/requirements.lock').read_text()
        self.assertIn('tornado==6.6', lock)
        self.assertIn('pymongo==4.19.0', lock)
        for unnecessary in ['requests', 'httpx', 'cryptography', 'gobiko', 'PyJWT']:
            self.assertNotIn(unnecessary, lock)

    def test_installer_has_no_start_stop_reload_or_business_file_deployment(self):
        import ast
        tree = ast.parse((ROOT / 'scripts/install_weblink_dashboard.py').read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.List):
                constants = [x.value for x in node.elts if isinstance(x, ast.Constant) and isinstance(x.value, str)]
                if constants and constants[0] == '/usr/bin/systemctl':
                    self.assertFalse(set(constants) & {'start', 'stop', 'restart', 'reload', 'enable', 'disable'})
        self.assertNotIn('main.py', installer.CODE)
        self.assertNotIn('runtime_config.py', installer.CODE)


if __name__ == '__main__':
    unittest.main()
