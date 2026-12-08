"""check_config.py: config.py problems found before they fail at runtime."""
import copy
import os
import tempfile
import unittest
from unittest import mock

from tests import support
import check_config

with open(os.path.join(support.ROOT, 'config.sample.py')) as f:
    _ns = {}
    exec(f.read(), _ns)
SAMPLE = _ns['config']


class CheckConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = self.tmp.name
        p = mock.patch.object(check_config, 'installed', return_value=True)
        self.installed = p.start()
        self.addCleanup(p.stop)

    def rrds(self, *names):
        for n in names:
            open(os.path.join(self.db, n), 'w').close()

    def run_check(self, config):
        return check_config.check(config, database_dir=self.db)

    def camp(self):
        """camp/quest-like: temperature only, no MQTT"""
        return {'site_display_name': 'Camp', 's3_bucket': 'b', 'temp_sensors': copy.deepcopy(SAMPLE['temp_sensors']),
                'gmail': dict(SAMPLE['gmail']), 'remote': dict(SAMPLE['remote'])}

    def test_sample_is_clean(self):
        self.rrds('temp.rrd', 'humidity.rrd', 'pressure.rrd', 'radon.rrd', 'lake_temp.rrd')
        self.assertEqual(self.run_check(SAMPLE), ([], []))

    def test_camp_like_config_is_clean(self):
        self.rrds('temp.rrd')
        self.assertEqual(self.run_check(self.camp()), ([], []))

    def test_missing_keys_the_move_tripped_over(self):
        self.rrds('temp.rrd', 'radon.rrd')
        c = self.camp()
        del c['s3_bucket']
        c['mqtt'] = {'host': 'h'}
        del c['site_display_name']
        errors, _ = self.run_check(c)
        self.assertTrue(any('s3_bucket' in e for e in errors))
        self.assertTrue(any('site_display_name' in e for e in errors))
        self.assertTrue(any('radon.rrd exists but radon_sensors is missing' in e for e in errors))

    def test_section_needed_only_with_its_rrd_and_not_when_switched_off(self):
        c = self.camp()
        self.assertEqual(self.run_check(c)[0], [])
        self.rrds('lake_temp.rrd')
        self.assertEqual(self.run_check(c)[0], [])        # lake_temp_sensors_disabled defaults to True
        c['lake_temp_sensors_disabled'] = False
        errors = self.run_check(c)[0]
        self.assertIn('database/lake_temp.rrd exists but lake_temp_sensors is missing', errors)

    def test_sensor_fields(self):
        c = self.camp()
        c['humidity_sensors'] = {14: {'name': 'Living Room'}}
        errors, warnings = self.run_check(c)
        self.assertIn("humidity_sensors[14] has no 'ds_name'", errors)
        self.assertIn("humidity_sensors[14] has no 'color' (charts use grey)", warnings)

    def test_optional_libraries(self):
        self.installed.side_effect = lambda m: False
        self.rrds('pressure.rrd')
        c = self.camp()
        c['mqtt'] = {'host': 'h'}
        c['pressure_sensors'] = copy.deepcopy(SAMPLE['pressure_sensors'])
        sensor = next(iter(c['temp_sensors'].values()))
        sensor.update(thermostat_enabled=True, heat_smart_plug_ip='1.2.3.4', thermostat_target=50,
                      thermostat_temp_variance=1)
        errors = ' '.join(self.run_check(c)[0])
        for lib in ('paho-mqtt', 'adafruit-circuitpython-bmp280', 'pyHS100'):
            self.assertIn(lib, errors)

    def test_warnings_for_typos_and_ignored_settings(self):
        c = self.camp()
        c.update(png_graph=False, linked_charts={'lake': 'http://x/'}, site={'titel': 'x'})
        errors, warnings = self.run_check(c)
        self.assertEqual(errors, [])
        text = ' '.join(warnings)
        for bit in ("unknown setting 'png_graph'", "unknown chart 'lake'", 'must start with https://',
                    "site: unknown setting 'titel'"):
            self.assertIn(bit, text)

    def test_broken_alert_and_backup_settings(self):
        c = self.camp()
        del c['gmail']['site_url']
        del c['remote']['path']
        errors = self.run_check(c)[0]
        self.assertIn("gmail has no 'site_url' (alert emails would fail)", errors)
        self.assertIn("remote has no 'path' (backups would fail)", errors)


class NtfyConfigTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()

    def problems(self, **settings):
        import check_config
        c = dict(support.TEST_CONFIG, **settings)
        with tempfile.TemporaryDirectory() as db:
            return check_config.check(c, database_dir=db)

    def test_good_url(self):
        errors, warnings = self.problems(ntfy={'url': 'https://ntfy.sh/camp-alerts', 'token': 'tk'})
        self.assertFalse([e for e in errors if 'ntfy' in e])
        self.assertFalse([w for w in warnings if 'ntfy' in w])

    def test_bad_urls(self):
        for bad in ({'url': 'https://ntfy.sh/'}, {'url': 'ntfy.sh/topic'}, {}, 'https://ntfy.sh/t'):
            errors = self.problems(ntfy=bad)[0]
            self.assertIn("ntfy needs a 'url' like 'https://ntfy.sh/<topic>' (alerts would fail)", errors, bad)

    def test_no_channel_warns(self):
        c = dict(support.TEST_CONFIG)
        c.pop('gmail', None)
        import check_config
        with tempfile.TemporaryDirectory() as db:
            warnings = check_config.check(c, database_dir=db)[1]
        self.assertIn("no ntfy or gmail settings: alerts are only written to the journal", warnings)


class DaemonStartCheckTest(unittest.TestCase):
    def test_errors_logged_and_emailed_once(self):
        import temperaturepi_daemon as d
        with mock.patch('check_config.check', return_value=(['s3_bucket is missing'], ['w'])), \
             mock.patch.object(d, 'log') as log, mock.patch('utils.sendAlert') as send:
            support.reset_config(site_display_name='Camp')
            support.TEST_CONFIG['gmail'] = {'username': 'u'}
            d.checkConfig()
        self.assertIn('config error: s3_bucket is missing', log.call_args_list[0][0][0])
        send.assert_called_once()
        self.assertEqual(send.call_args[0][0][0], 'config.py problems on Camp')


class DropIdIndexesMigrationTest(unittest.TestCase):
    def test_redundant_id_indexes_dropped(self):
        import sqlite3
        import utils
        conn = sqlite3.connect(':memory:')
        with open(os.path.join(support.ROOT, 'sensor_values_schema.sql')) as f:
            conn.executescript(f.read())
        conn.executescript('CREATE INDEX idx_sensor_readings_id ON sensor_readings (id);'
                           'CREATE INDEX idx_sensor_readings_id_timestamp ON sensor_readings (id, timestamp);')
        self.assertIn(1, utils.migrate(conn))
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertNotIn('idx_sensor_readings_id', names)
        self.assertNotIn('idx_sensor_readings_id_timestamp', names)

    def test_runs_on_a_database_without_them(self):
        import sqlite3
        import utils
        conn = sqlite3.connect(':memory:')
        with open(os.path.join(support.ROOT, 'sensor_values_schema.sql')) as f:
            conn.executescript(f.read())
        self.assertIn(1, utils.migrate(conn))


if __name__ == '__main__':
    unittest.main()
