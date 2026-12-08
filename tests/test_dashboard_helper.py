import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from dashboard_core import UNITS

spec = importlib.util.spec_from_file_location('ops_helper_test', Path(__file__).resolve().parents[1] / 'scripts/weblink_dashboard_admin.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class HelperTests(unittest.TestCase):
    def test_api_and_helper_allowlists_match(self):
        self.assertEqual(helper.UNITS, UNITS)

    def test_control_and_arbitrary_arguments_never_exist(self):
        for args in [['start', 'weblink'], ['stop', 'weblink'], ['restart', 'weblink'],
                     ['logs', '../../etc/shadow', '20'], ['logs', 'weblink', '501'],
                     ['logs', 'weblink', '20', '/etc/shadow'], ['apps', '--all'],
                     ['command', '/bin/sh'], ['logs', 'weblink', '1;id']]:
            with self.subTest(args=args), self.assertRaises(helper.Refused):
                helper.dispatch(args)

    def test_delivery_flag_fails_closed_to_unknown(self):
        self.assertIs(helper.delivery_state('WEBLINK_ENABLE_DELIVERY="0"'), False)
        self.assertIs(helper.delivery_state("WEBLINK_ENABLE_DELIVERY='1'"), True)
        for value in ['', 'WEBLINK_ENABLE_DELIVERY=garbage', 'WEBLINK_ENABLE_DELIVERY=$(id)',
                      'WEBLINK_ENABLE_DELIVERY=0\nWEBLINK_ENABLE_DELIVERY=1',
                      'WEBLINK_ENABLE_DELIVERY="0\n"']:
            self.assertIsNone(helper.delivery_state(value))

    def test_free_text_logs_are_not_browser_output(self):
        private = 'password=synthetic-secret token=synthetic-token Authorization: Bearer x 090-1234-5678 山田太郎 東京都新宿区 <script>alert(1)</script>'
        self.assertTrue(helper.safe_log_message(private)[1])
        output = helper.safe_log_message(private)[0]
        self.assertNotIn('synthetic', output)
        self.assertNotIn('山田', output)
        self.assertEqual(helper.safe_log_message('SMS provider request failed'), ('SMS provider request failed', False))
        self.assertTrue(helper.safe_log_message('SMS provider request failed password=x')[1])

    def test_log_bounds_and_failure_distinguished_from_empty(self):
        lines = '\n'.join(json.dumps({'MESSAGE': 'private text', 'PRIORITY': '6', '__REALTIME_TIMESTAMP': '1700000000000000'}) for _ in range(500))
        with patch.object(helper, 'command', return_value=(lines, 0, True)) as run:
            result = helper.logs('weblink', '500')
        self.assertEqual(len(result['records']), 500)
        self.assertTrue(result['truncated'])
        self.assertNotIn('private text', json.dumps(result))
        self.assertIn('--lines=500', run.call_args.args[0])
        with patch.object(helper, 'command', return_value=('', 1, False)):
            with self.assertRaises(helper.Refused):
                helper.logs('weblink', '30')
        with patch.object(helper, 'command', return_value=('', 0, False)):
            self.assertEqual(helper.logs('weblink', '30')['records'], [])

    def test_cron_hides_arguments_values_and_comments(self):
        text = '# private-name\nPASSWORD=synthetic-value\n@reboot /usr/bin/python /private/script.py --password=synthetic-secret\n*/5 * * * * /usr/bin/curl https://private.invalid?token=synthetic-key\n'
        result = helper.safe_crontab(text)
        self.assertEqual(result[1]['schedule'], '@reboot')
        serialized = json.dumps(result)
        for private in ['synthetic', 'private-name', 'private.invalid', '/private/']:
            self.assertNotIn(private, serialized)

    def test_apps_distinguish_main_pid_and_cgroup_count(self):
        text = '\n\n'.join('Id='+unit+'\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nUnitFileState=disabled\nMainPID=0\nNRestarts=0\nMemoryCurrent=[not set]\nControlGroup=/system.slice/'+unit for unit in UNITS.values())
        with patch.object(helper, 'command', return_value=(text, 0, False)), patch.object(helper, 'processes', return_value={'count': 7, 'processes': []}):
            result = helper.apps()['services'][0]
        self.assertEqual(result['MainPID'], 0)
        self.assertEqual(result['cgroup']['count'], 7)
        self.assertIsNone(result['MemoryCurrent'])
        self.assertEqual(result['ActiveState'], 'inactive')

    def test_fixed_file_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'target'; target.write_text('synthetic')
            link=Path(d)/'link'; link.symlink_to(target)
            with self.assertRaises(OSError):
                helper.fixed_file(link)

    def test_timer_zero_is_unset_and_microseconds_have_timezone(self):
        self.assertIsNone(helper.timer_timestamp(0))
        self.assertIsNone(helper.timer_timestamp('n/a'))
        self.assertTrue(helper.timer_timestamp(1700000000000000).endswith('+09:00'))

    def test_child_output_and_timeout_are_bounded(self):
        result, code, truncated = helper.command([sys.executable, '-c', 'import sys; sys.stdout.write("x"*1000000)'], maximum=1024)
        self.assertLessEqual(len(result), 1024)
        self.assertTrue(truncated)
        start = time.monotonic()
        with self.assertRaises(helper.Refused):
            helper.command([sys.executable, '-c', 'import time; time.sleep(10)'], timeout=.05)
        self.assertLess(time.monotonic()-start, 2)
