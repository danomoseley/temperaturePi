import unittest
from unittest import mock

from tests import support
import humidity


class HumidityMedianTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(humidity_sensors={14: {'name': 'Living Room', 'ds_name': 'living_room', 'rrd_order': 1}})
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


if __name__ == '__main__':
    unittest.main()
