import ast
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nginx_preparation_test', ROOT / 'scripts/prepare_weblink_production_nginx.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class ProductionNginxTests(unittest.TestCase):
    def test_alternate_config_has_candidate_and_separate_pid(self):
        active = 'pid /run/nginx.pid;\nevents {}\nhttp { include /etc/nginx/conf.d/*.conf; }\n'
        production = Path('/etc/nginx/prepared/production-0123456789ab/weblink-production.conf')
        result = prepare.check_main(active, production)
        self.assertIn('include /etc/nginx/conf.d/*.conf;', result)
        self.assertIn('include ' + str(production) + ';', result)
        self.assertIn('pid /run/nginx-weblink-production-check.pid;', result)
        self.assertNotIn(str(production), active)
        for path in ['/etc/nginx/conf.d/active.conf', '/tmp/a;evil.conf', '/etc/nginx/prepared/x/../weblink-production.conf']:
            with self.assertRaises(prepare.PreparationError):
                prepare.check_main(active, Path(path))

    def test_unknown_active_layout_is_refused(self):
        for text in ['events {} http {}', 'pid /run/nginx.pid; include /etc/nginx/conf.d/*.conf; include /etc/nginx/conf.d/*.conf;']:
            with self.assertRaises(prepare.PreparationError):
                prepare.check_main(text, Path('/etc/nginx/prepared/production-x/weblink-production.conf'))

    def test_only_regular_public_assets_are_selected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'loading.gif').write_bytes(b'synthetic')
            self.assertEqual([str(relative) for _, relative in prepare.safe_static_sources(root)], ['loading.gif'])
            (root / 'main.py').write_text('private')
            with self.assertRaises(prepare.PreparationError):
                prepare.safe_static_sources(root)

    def test_symlinks_and_hidden_files_cannot_be_published(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); asset = root / 'asset.gif'; asset.write_bytes(b'synthetic')
            link = root / 'linked.gif'; link.symlink_to(asset)
            with self.assertRaises(prepare.PreparationError):
                prepare.safe_static_sources(root)
            link.unlink()
            (root / '.env').write_text('synthetic')
            with self.assertRaises(prepare.PreparationError):
                prepare.safe_static_sources(root)

    def test_production_proxy_preserves_legacy_contract_and_isolated_management(self):
        config = (ROOT / 'deploy/nginx/weblink-production.conf').read_text()
        for directive in ['listen 80;', 'server 127.0.0.1:59100;', 'client_max_body_size 50M;',
                          'keepalive_timeout 65;', 'proxy_set_header Host $http_host;',
                          'proxy_set_header X-Real-IP $remote_addr;', 'proxy_set_header X-Scheme $scheme;',
                          'proxy_redirect off;', 'proxy_next_upstream off;',
                          'proxy_pass http://weblink_outbound_backend;',
                          'alias /var/lib/weblink-nginx/static/;', 'location = /ops { return 404; }']:
            self.assertIn(directive, config)
        self.assertNotIn('64800', config)
        self.assertNotIn('auth_basic ', config)
        self.assertNotIn('/var/www/html/WebLinkApp', config)
        log = config.split('log_format weblink_outbound_safe', 1)[1].split(';', 1)[0]
        for value in ['$request_uri', '$args', '$request_body', '$http_authorization', '$remote_addr', '$http_referer']:
            self.assertNotIn(value, log)

    def test_preparer_never_activates_services_or_firewall(self):
        tree = ast.parse((ROOT / 'scripts/prepare_weblink_production_nginx.py').read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.List):
                args = [x.value for x in node.elts if isinstance(x, ast.Constant) and isinstance(x.value, str)]
                if args and args[0] == '/usr/bin/systemctl':
                    self.assertEqual(args[1], 'show')
                if args and args[0] == '/usr/bin/firewall-cmd':
                    self.assertNotIn('--add-service=http', args)
                    self.assertIn('--list-all', args)
                if args and args[0] == '/usr/sbin/nginx':
                    self.assertIn(args[1], {'-t', '-T'})


if __name__ == '__main__':
    unittest.main()
