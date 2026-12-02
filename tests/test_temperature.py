import os
import tempfile
import unittest
from unittest import mock

from tests import support
import temperature


class ReadW1SensorTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.w1 = self.dir.name

    def tearDown(self):
        self.dir.cleanup()

    def read(self, **kw):
        support.write_probe(self.w1, '28-x', **kw)
        return temperature.readW1Sensor(os.path.join(self.w1, '28-x', 'w1_slave'))

    def test_good_reading(self):
        temp_f, reason = self.read(raw=30500)
        self.assertAlmostEqual(temp_f, 86.9)
        self.assertIsNone(reason)

    def test_negative_reading(self):
        temp_f, _ = self.read(raw=-12250)
        self.assertAlmostEqual(temp_f, 9.95)

    def test_crc_failure(self):
        temp_f, reason = self.read(raw=20000, crc='NO')
        self.assertIsNone(temp_f)
        self.assertIn('CRC', reason)

    def test_power_on_reset_value_rejected(self):
        temp_f, reason = self.read(raw=85000)
        self.assertIsNone(temp_f)
        self.assertIn('85.0', reason)


class ReadSensorsTest(unittest.TestCase):
    """readSensors against a temp directory of fake probes, an in-memory DB and no rrdtool."""

    def setUp(self):
        support.reset_config()
        self.db = support.fresh_db()
        # The well pipe, bedroom and cellar exist from provisioning; the stove was added later.
        self.db.executemany('INSERT INTO sensors (serial_code, name) VALUES (?, ?)',
                            [('28-well', 'Well Pipe'), ('28-bedroom', 'Bedroom'), ('28-cellar', 'Cellar')])
        self.dir = tempfile.TemporaryDirectory()
        self.w1 = self.dir.name
        self.state = os.path.join(self.w1, 'alert_state.json')
        self.commands = []
        for p in [
            mock.patch.object(temperature, 'W1_DEVICES_DIR', self.w1),
            mock.patch.object(temperature, 'loadW1Modules'),
            mock.patch.object(temperature, 'getstatusoutput',
                              side_effect=lambda c: (self.commands.append(c), (0, ''))[1]),
            mock.patch('time.sleep'),
            mock.patch('utils._alertStatePath', return_value=self.state),
            mock.patch('builtins.print'),
        ]:
            p.start()
            self.addCleanup(p.stop)
        for serial, t in [('28-well', 40), ('28-bedroom', 65), ('28-stove', 200), ('28-cellar', 50)]:
            support.write_probe(self.w1, serial, t)

    def tearDown(self):
        self.dir.cleanup()

    def rrd_values(self):
        [cmd] = [c for c in self.commands if 'rrdtool update' in c]
        return cmd.split(' N:')[1].split(':')

    def test_all_good(self):
        data, alerts = temperature.readSensors()
        self.assertEqual(alerts, {})
        self.assertEqual(set(data), {'well', 'bedroom', 'woodstove', 'cellar'})
        self.assertAlmostEqual(data['woodstove'], 200, places=1)

    def test_stove_is_logged_but_kept_out_of_rrd(self):
        temperature.readSensors()
        # Three RRD slots (well, bedroom, cellar by rrd_order); the stove has none.
        self.assertEqual([round(float(v)) for v in self.rrd_values()], [40, 65, 50])

    def test_sensor_added_after_provisioning_gets_a_db_row(self):
        temperature.readSensors()
        row = self.db.execute("SELECT s.name, r.value FROM sensor_readings r JOIN sensors s "
                              "ON s.id = r.sensor_id WHERE s.serial_code = '28-stove'").fetchone()
        self.assertEqual(row[0], 'Woodstove')
        self.assertAlmostEqual(row[1], 200, places=1)

    def test_reading_above_sensor_max_is_rejected(self):
        support.write_probe(self.w1, '28-stove', 400)
        data, alerts = temperature.readSensors()
        self.assertNotIn('woodstove', data)
        self.assertIn('outside -100 to 250', alerts['read_failed:28-stove'])

    def test_default_max_still_120(self):
        support.write_probe(self.w1, '28-bedroom', 130)
        data, alerts = temperature.readSensors()
        self.assertNotIn('bedroom', data)
        self.assertIn('read_failed:28-bedroom', alerts)
        self.assertEqual(self.rrd_values()[1], 'NaN')

    def test_one_bad_read_then_good_is_not_an_alert(self):
        real = temperature.readW1Sensor
        calls = {'n': 0}

        def flaky(path):
            if '28-bedroom' in path and calls['n'] == 0:
                calls['n'] += 1
                return None, 'CRC check failed (NO)'
            return real(path)

        with mock.patch.object(temperature, 'readW1Sensor', side_effect=flaky):
            data, alerts = temperature.readSensors()
        self.assertEqual(alerts, {})
        self.assertIn('bedroom', data)

    def test_five_crc_failures_is_an_alert(self):
        support.write_probe(self.w1, '28-bedroom', 65, crc='NO')
        _, alerts = temperature.readSensors()
        self.assertIn('CRC check failed', alerts['read_failed:28-bedroom'])

    def test_missing_sensor(self):
        support.remove_probe(self.w1, '28-cellar')
        _, alerts = temperature.readSensors()
        self.assertEqual(list(alerts), ['missing:28-cellar'])

    def test_missing_disabled_sensor_is_not_an_alert(self):
        support.TEST_CONFIG['temp_sensors']['28-cellar']['disabled'] = True
        support.remove_probe(self.w1, '28-cellar')
        _, alerts = temperature.readSensors()
        self.assertEqual(alerts, {})

    def test_unconfigured_probe_is_ignored(self):
        support.write_probe(self.w1, '28-newprobe', 70)
        data, alerts = temperature.readSensors()
        self.assertEqual(alerts, {})
        self.assertEqual(len(data), 4)

    def test_below_threshold(self):
        support.write_probe(self.w1, '28-well', 31.5)
        _, alerts = temperature.readSensors()
        self.assertIn('below threshold of 32', alerts['below_threshold:28-well'])

    def test_hysteresis_keeps_alert_until_threshold_plus_one(self):
        support.write_probe(self.w1, '28-well', 32.5)
        # Not alerting yet: 32.5 is above 32, no alert.
        self.assertEqual(temperature.readSensors()[1], {})
        # Already alerting: 32.5 is within threshold + 1, so it stays active.
        with mock.patch.object(temperature, 'getActiveAlertKeys', return_value={'below_threshold:28-well'}):
            _, alerts = temperature.readSensors()
            self.assertIn('not yet 33', alerts['below_threshold:28-well'])
            support.write_probe(self.w1, '28-well', 33.2)
            self.assertEqual(temperature.readSensors()[1], {})


class ProcessTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        for p in [mock.patch('os.path.exists', return_value=True),  # skip provisioning the real DB
                  mock.patch('builtins.print')]:
            p.start()
            self.addCleanup(p.stop)

    def test_crash_is_alerted_without_recovering_others(self):
        with mock.patch.object(temperature, 'readSensors', side_effect=ZeroDivisionError('boom')), \
             mock.patch.object(temperature, 'processAlerts') as process_alerts:
            self.assertEqual(temperature.process(), {})
        alerts = process_alerts.call_args.args[0]
        self.assertIn('boom', alerts['exception:temperature'])
        self.assertTrue(process_alerts.call_args.kwargs['partial'])

    def test_no_gmail_config_means_no_email(self):
        del support.TEST_CONFIG['gmail']
        with mock.patch.object(temperature, 'readSensors', return_value=({}, {'k': 'msg'})), \
             mock.patch.object(temperature, 'processAlerts') as process_alerts:
            temperature.process()
        process_alerts.assert_not_called()


if __name__ == '__main__':
    unittest.main()
