import unittest
from unittest import mock

from tests import support
import humidity


class HumidityMedianTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(humidity_sensors={14: {'name': 'Living Room', 'ds_name': 'living_room', 'rrd_order': 1}})
        self.db = support.fresh_db()
        p = mock.patch('time.sleep')
        p.start()
        self.addCleanup(p.stop)

    def read(self, dht_outputs):
        outputs = iter(dht_outputs)
        commands = []

        def fake(cmd):
            commands.append(cmd)
            if cmd == 'ps aux':
                return 0, 'root 714 /usr/bin/pigpiod -l -s 10'
            if 'DHTXXD' in cmd:
                return 0, next(outputs)
            return 0, ''   # rrdtool update
        with mock.patch.object(humidity, 'getstatusoutput', side_effect=fake):
            data, errors = humidity.readHumiditySensors()
        return data, errors, commands

    def test_median_of_three_throws_out_a_bad_reading(self):
        data, errors, commands = self.read(['0 19.1 43.6', '0 19.1 99.9', '0 19.1 43.8'])
        self.assertEqual(errors, [])
        self.assertEqual(data, {'living_room': 43.8})
        self.assertEqual(sum('DHTXXD' in c for c in commands), 3)
        self.assertTrue(any(c.endswith('humidity.rrd N:43.8') for c in commands))

    def test_reading_is_also_stored_in_the_database(self):
        self.read(['0 19.1 43.6', '0 19.1 43.7', '0 19.1 43.8'])
        rows = self.db.execute('SELECT s.serial_code, s.name, r.value FROM sensor_readings r '
                               'JOIN sensors s ON s.id = r.sensor_id').fetchall()
        self.assertEqual(rows, [('humidity-living_room', 'Living Room Humidity', 43.7)])

    def test_failed_reads_are_retried(self):
        data, errors, _ = self.read(['2', '0 19.1 40.0', '1', '0 19.1 41.0', '0 19.1 42.0'])
        self.assertEqual(data, {'living_room': 41.0})

    def test_five_failures_is_an_error(self):
        data, errors, _ = self.read(['2'] * 5)
        self.assertIn('5 failed attempts', errors[0])

    def test_starts_pigpiod_with_10us_sampling_if_not_running(self):
        calls = []
        def fake(cmd):
            calls.append(cmd)
            return (0, '') if cmd != 'ps aux' else (0, 'nothing here')
        with mock.patch.object(humidity, 'getstatusoutput', side_effect=fake):
            humidity.readHumiditySensors()
        self.assertIn('sudo pigpiod -l -s 10', calls)


class HumidityAlertTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(humidity_sensors={14: {'name': 'Living Room', 'ds_name': 'living_room', 'rrd_order': 1}},
                             ntfy={'url': 'https://ntfy.example/topic'})
        humidity.failed_runs, humidity.alert_sent_at = 0, None
        p = mock.patch.object(humidity, 'sendAlert', return_value=True)
        self.send = p.start()
        self.addCleanup(p.stop)

    def run_with(self, ok, now=1000.0):
        result = ({'living_room': 40.0}, []) if ok else ({}, ['5 failed attempts at reading humidity on pin 14'])
        with mock.patch.object(humidity, 'readHumiditySensors', return_value=result), \
             mock.patch('time.time', return_value=now):
            humidity.process()

    def test_single_misses_never_alert(self):
        for ok in [False, True, False, False, True, False, True]:
            self.run_with(ok)
        self.send.assert_not_called()

    def test_third_failed_run_alerts_once_then_recovery(self):
        for _ in range(5):
            self.run_with(False)
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('3 runs in a row', self.send.call_args[0][0][0])
        self.run_with(True)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.send.call_args, mock.call(['Humidity sensors reading again'], priority='default'))
        self.run_with(True)
        self.assertEqual(self.send.call_count, 2)

    def test_repeats_after_alert_repeat_hours(self):
        for i in range(3):
            self.run_with(False, now=1000.0 + i * 300)
        self.run_with(False, now=1000.0 + 3 * 3600)
        self.assertEqual(self.send.call_count, 1)
        self.run_with(False, now=1600.0 + 4 * 3600)
        self.assertEqual(self.send.call_count, 2)

    def test_failed_send_is_retried_next_run(self):
        self.send.return_value = False
        for _ in range(3):
            self.run_with(False)
        self.send.return_value = True
        self.run_with(False)
        self.assertEqual(self.send.call_count, 2)
        self.assertIsNotNone(humidity.alert_sent_at)

    def test_no_alert_settings_only_logs(self):
        cfg = support.reset_config(humidity_sensors={})
        cfg.pop('gmail', None)
        cfg.pop('ntfy', None)
        for _ in range(4):
            self.run_with(False)
        self.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
