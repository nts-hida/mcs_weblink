import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('application_cron_test', Path(__file__).resolve().parents[1] / 'scripts/install_weblink_app_cron.py')
cron = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cron)


class ApplicationCronTests(unittest.TestCase):
    def test_administrator_content_is_preserved_byte_for_byte_and_install_is_idempotent(self):
        admin = '# administrator owned\nMAILTO=admin@example.invalid\n0 1 * * * /usr/sbin/administrator-job --keep\n'
        value = cron.merge(admin)
        self.assertEqual(value, admin + cron.BLOCK)
        self.assertEqual(cron.merge(value), value)
        self.assertNotIn('python ', value)

    def test_managed_block_update_preserves_content_on_both_sides(self):
        old = 'head\n' + cron.BEGIN + '\n# old application entries\n' + cron.END + '\n' + 'tail\n'
        self.assertEqual(cron.merge(old), 'head\n' + cron.BLOCK + 'tail\n')

    def test_duplicate_legacy_app_startup_and_broken_markers_are_refused(self):
        for value in [cron.BEGIN, cron.BLOCK * 2, '@reboot python /var/www/html/WebLinkApp/main.py\n']:
            with self.assertRaises(ValueError): cron.merge(value)


if __name__ == '__main__':
    unittest.main()
