import json
import os
from datetime import datetime
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests import support


def install_paho_stub():
    """A stand-in for paho-mqtt (not needed on dev machines)."""
    client_cls = mock.MagicMock(name='Client')
    mqtt = types.SimpleNamespace(Client=client_cls, MQTT_ERR_SUCCESS=0,
                                 CallbackAPIVersion=types.SimpleNamespace(VERSION2='v2'))
    paho = types.ModuleType('paho'); paho.mqtt = types.ModuleType('paho.mqtt')
    paho.mqtt.client = mqtt
    sys.modules.update({'paho': paho, 'paho.mqtt': paho.mqtt, 'paho.mqtt.client': mqtt})
    return client_cls


install_paho_stub()
# upload_graphs pulls in hardware and AWS modules; stub them only while importing the daemon.
_hardware = {name: mock.MagicMock() for name in ['pressure', 'radon', 'boto3', 'graphs']}
with mock.patch.dict(sys.modules, _hardware):
    sys.modules.pop('upload_graphs', None)
    import temperaturepi_daemon as daemon
    sys.modules.pop('upload_graphs', None)
import mqtt_client

SETTINGS = {'interval_seconds': 10, 'heartbeat_seconds': 300, 'sensors': [
    {'serial': '28-heater', 'key': 'basement_heater'},
    {'serial': '28-stove', 'key': 'woodstove', 'null_on_error': True}]}


class HighResolutionTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(daemon.temperature, 'W1_DEVICES_DIR', self.dir.name)
        p.start(); self.addCleanup(p.stop)
        self.published = []
        self.connected = True
        self.hr = daemon.HighResolution(SETTINGS, self.publish, 'temperaturePi/test/sensors_high_resolution')

    def publish(self, topic, payload):
        if self.connected:
            self.published.append((topic, payload))
        return self.connected

    def probes(self, heater=None, stove=None, crc='YES'):
        for serial, temp_f in [('28-heater', heater), ('28-stove', stove)]:
            path = os.path.join(self.dir.name, serial)
            if temp_f is None:
                if os.path.isdir(path):
                    import shutil; shutil.rmtree(path)
            else:
                support.write_probe(self.dir.name, serial, temp_f, crc=crc)

    def step(self, now):
        with mock.patch.object(daemon.temperature, 'bulkConvert', return_value=False):
            return self.hr.step(now)

    def test_message_matches_old_script(self):
        self.probes(heater=53.6, stove=81.27)
        self.assertTrue(self.step(1000))
        topic, payload = self.published[-1]
        self.assertEqual(topic, 'temperaturePi/test/sensors_high_resolution')
        self.assertEqual(payload, '{"basement_heater":53.6,"woodstove":81.3}')

    def test_failed_reads_omit_heater_and_null_stove(self):
        self.probes(heater=None, stove=None)
        self.step(1000)
        self.assertEqual(json.loads(self.published[-1][1]), {'woodstove': None})

    def test_crc_failure_counts_as_failed_read(self):
        self.probes(heater=53.6, stove=80, crc='NO')
        self.step(1000)
        self.assertEqual(json.loads(self.published[-1][1]), {'woodstove': None})

    def test_publishes_on_change_or_heartbeat_only(self):
        self.probes(heater=53.6, stove=80)
        self.assertTrue(self.step(1000))
        self.assertFalse(self.step(1010))          # same values
        self.assertTrue(self.step(1300))           # heartbeat
        self.probes(heater=60.0, stove=80)
        self.assertTrue(self.step(1310))           # changed
        self.assertEqual(len(self.published), 3)

    def test_unpublished_message_is_retried(self):
        self.probes(heater=53.6, stove=80)
        self.connected = False
        self.assertFalse(self.step(1000))
        self.connected = True
        self.assertTrue(self.step(1010))

    def test_bulk_read_uses_temperature_files(self):
        self.probes(heater=53.6, stove=80)
        for serial, raw in [('28-heater', 12000), ('28-stove', 30000)]:
            with open(os.path.join(self.dir.name, serial, 'temperature'), 'w') as f:
                f.write('%d\n' % raw)
        with mock.patch.object(daemon.temperature, 'bulkConvert', return_value=True):
            self.hr.step(1000)
        self.assertEqual(json.loads(self.published[-1][1]), {'basement_heater': 53.6, 'woodstove': 86.0})

    def test_holds_the_bus_lock(self):
        self.probes(heater=53.6, stove=80)
        seen = []
        real = daemon.temperature.readW1Sensor
        def spy(path):
            seen.append(daemon.temperature.W1_LOCK.locked())
            return real(path)
        with mock.patch.object(daemon.temperature, 'readW1Sensor', side_effect=spy):
            self.step(1000)
        self.assertEqual(seen, [True, True])


class ScheduleAndIsolationTest(unittest.TestCase):
    def test_next_boundary(self):
        self.assertEqual(daemon.nextBoundary(1000), 1200)
        self.assertEqual(daemon.nextBoundary(1199.9), 1200)
        self.assertEqual(daemon.nextBoundary(1200), 1500)   # a run just started: the next one

    def test_missed_slot_only_just_after_a_mark_that_did_not_run(self):
        self.assertEqual(daemon.missedSlot(1221, None), 1200)       # restarted 21 s late
        self.assertEqual(daemon.missedSlot(1221, 900), 1200)        # last run was an earlier slot
        self.assertIsNone(daemon.missedSlot(1221, 1200))            # the stopped process ran it
        self.assertIsNone(daemon.missedSlot(1200 + daemon.CATCH_UP_SECONDS, None))   # too late: wait
        self.assertIsNone(daemon.missedSlot(1499, None))

    def test_startup_catches_up_then_records_each_run(self):
        stop = mock.Mock()
        stop.wait.side_effect = [False, True]      # one scheduled run, then stop
        runs = []
        state = {'last_slow_run_slot': 900}
        with mock.patch.object(daemon.time, 'time', side_effect=[1221, 1221, 1221, 1501, 1501, 1501]), \
             mock.patch.object(daemon.utils, 'getState', side_effect=lambda k, d=None: state.get(k, d)), \
             mock.patch.object(daemon.utils, 'setState', side_effect=state.__setitem__), \
             mock.patch.object(daemon, 'runSlowJob', side_effect=lambda s3, p, now: runs.append(now)), \
             mock.patch('builtins.print'):
            daemon.slowLoop(None, None, stop)
        self.assertEqual([int(n.timestamp()) for n in runs], [1201, 1501])
        self.assertEqual(state['last_slow_run_slot'], 1500)

    def test_no_catch_up_when_the_slot_already_ran(self):
        stop = mock.Mock()
        stop.wait.return_value = True
        with mock.patch.object(daemon.time, 'time', return_value=1221), \
             mock.patch.object(daemon.utils, 'getState', return_value=1200), \
             mock.patch.object(daemon, 'runSlowJob') as run:
            daemon.slowLoop(None, None, stop)
        run.assert_not_called()

    def test_slow_job_passes_shared_client_and_publisher(self):
        s3, publish = object(), object()
        with mock.patch.object(daemon.upload_graphs, 'process') as process, \
             mock.patch.object(daemon.lake_temp, 'checkBuoy') as check:
            daemon.runSlowJob(s3, publish, now=datetime(2026, 12, 2, 14, 20))
        process.assert_called_once_with(s3=s3, publish=publish)
        check.assert_not_called()

    def test_buoy_check_on_the_hour_even_if_the_run_failed(self):
        with mock.patch.object(daemon.upload_graphs, 'process', side_effect=RuntimeError('boom')), \
             mock.patch.object(daemon.lake_temp, 'checkBuoy') as check, mock.patch('builtins.print'):
            daemon.runSlowJob(None, None, now=datetime(2026, 12, 2, 14, 0, 30))
        check.assert_called_once()

    def test_slow_job_exception_is_logged_not_raised(self):
        with mock.patch.object(daemon.upload_graphs, 'process', side_effect=RuntimeError('boom')), \
             mock.patch.object(daemon.lake_temp, 'checkBuoy'), \
             mock.patch('builtins.print') as printed:
            daemon.runSlowJob(None, None, now=datetime(2026, 12, 2, 14, 20))
        self.assertIn('boom', printed.call_args[0][0])

    def test_fast_loop_survives_errors_and_stops(self):
        stop = mock.Mock()
        stop.is_set.side_effect = [False, False, True]
        hr = mock.Mock(interval=10)
        hr.step.side_effect = [OSError('bus gone'), True]
        with mock.patch('builtins.print'):
            daemon.fastLoop(hr, stop)
        self.assertEqual(hr.step.call_count, 2)


class MqttConnectionTest(unittest.TestCase):
    def setUp(self):
        self.client = mqtt_client.mqtt.Client.return_value
        self.client.reset_mock()

    def test_will_and_async_connect(self):
        mqtt_client.MqttConnection('broker.invalid', 'red_camp')
        self.client.will_set.assert_called_once_with('temperaturePi/red_camp/status', 'offline', qos=1, retain=True)
        self.client.connect_async.assert_called_once_with('broker.invalid', 1883, keepalive=60)
        self.client.loop_start.assert_called_once()

    def test_online_on_connect(self):
        conn = mqtt_client.MqttConnection('b', 'red_camp')
        conn._on_connect(self.client, None, None, mock.Mock(is_failure=False), None)
        self.client.publish.assert_called_with('temperaturePi/red_camp/status', 'online', qos=1, retain=True)

    def test_publish_retained_and_not_when_disconnected(self):
        conn = mqtt_client.MqttConnection('b', 'red_camp')
        self.client.is_connected.return_value = False
        self.assertFalse(conn.publish('t', 'p'))
        self.client.is_connected.return_value = True
        self.client.publish.return_value.rc = 0
        self.assertTrue(conn.publish('t', 'p'))
        self.client.publish.assert_called_with('t', 'p', qos=0, retain=True)

    def test_close_says_offline(self):
        conn = mqtt_client.MqttConnection('b', 'red_camp')
        self.client.is_connected.return_value = True
        conn.close()
        self.client.publish.assert_called_with('temperaturePi/red_camp/status', 'offline', qos=1, retain=True)
        self.client.disconnect.assert_called_once()


class BackupScheduleTest(unittest.TestCase):
    def test_seconds_until_minute(self):
        self.assertEqual(daemon.secondsUntilMinute(datetime(2026, 12, 2, 10, 15, 30), 17), 90)
        self.assertEqual(daemon.secondsUntilMinute(datetime(2026, 12, 2, 10, 17, 0), 17), 3600)
        self.assertEqual(daemon.secondsUntilMinute(datetime(2026, 12, 2, 10, 17, 1), 17), 3599)
        self.assertEqual(daemon.secondsUntilMinute(datetime(2026, 12, 2, 10, 50, 0), 17), 27 * 60)


if __name__ == '__main__':
    unittest.main()
