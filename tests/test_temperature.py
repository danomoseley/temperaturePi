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

    def make_bus(self, temps_milli):
        """Fake bus master with therm_bulk_read, plus kernel 'temperature' files for the probes."""
        bus = os.path.join(self.w1, 'w1_bus_master1')
        os.makedirs(bus, exist_ok=True)
        with open(os.path.join(bus, 'therm_bulk_read'), 'w') as f:
            f.write('1\n')
        for serial, raw in temps_milli.items():
            with open(os.path.join(self.w1, serial, 'temperature'), 'w') as f:
                f.write('%d\n' % raw)

    def test_bulk_read_uses_temperature_files(self):
        # temperature files differ from w1_slave so we can tell which was read
        self.make_bus({'28-well': 5000, '28-bedroom': 20000, '28-stove': 90000, '28-cellar': 10000})
        with mock.patch.object(temperature, '_writeTrigger', return_value=True) as write:
            data, alerts = temperature.readSensors()
        write.assert_called_once()
        self.assertEqual(alerts, {})
        self.assertAlmostEqual(data['well'], 41.0)
        self.assertAlmostEqual(data['woodstove'], 194.0)

    def test_bulk_falls_back_to_w1_slave(self):
        # cellar has no temperature file and bedroom reports the reset value: both fall back
        self.make_bus({'28-well': 5000, '28-bedroom': 85000, '28-stove': 90000})
        with mock.patch.object(temperature, '_writeTrigger', return_value=True):
            data, alerts = temperature.readSensors()
        self.assertEqual(alerts, {})
        self.assertAlmostEqual(data['bedroom'], 65, places=1)   # from w1_slave
        self.assertAlmostEqual(data['cellar'], 50, places=1)

    def test_no_bulk_when_kernel_ignored_the_trigger(self):
        # Flag still 0 after the write means no conversion happened (seen with a missing newline).
        self.make_bus({'28-well': 5000})
        with open(os.path.join(self.w1, 'w1_bus_master1', 'therm_bulk_read'), 'w') as f:
            f.write('0\n')
        with mock.patch.object(temperature, '_writeTrigger', return_value=True):
            self.assertFalse(temperature.bulkConvert())
            data, _ = temperature.readSensors()
        self.assertAlmostEqual(data['well'], 40, places=1)   # w1_slave, not the stale temperature file

    def test_no_bulk_when_sudo_fails(self):
        self.make_bus({'28-well': 5000})
        with mock.patch.object(temperature, '_writeTrigger', return_value=False):
            self.assertFalse(temperature.bulkConvert())
            data, _ = temperature.readSensors()
        self.assertAlmostEqual(data['well'], 40, places=1)   # w1_slave, not the 41.0 temperature file

    def test_trigger_written_directly_with_newline(self):
        path = os.path.join(self.w1, 'trigger')
        open(path, 'w').close()
        with mock.patch('subprocess.run') as run:
            self.assertTrue(temperature._writeTrigger(path))
        run.assert_not_called()
        with open(path) as f:
            self.assertEqual(f.read(), 'trigger\n')

    def test_trigger_falls_back_to_sudo(self):
        with mock.patch('builtins.open', side_effect=PermissionError), \
             mock.patch('subprocess.run', return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(temperature._writeTrigger('/sys/x/therm_bulk_read'))
        self.assertEqual(run.call_args.args[0], ['sudo', '-n', 'tee', '/sys/x/therm_bulk_read'])
        self.assertEqual(run.call_args.kwargs['input'], 'trigger\n')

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
