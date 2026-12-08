import builtins
import json
import os
import runpy
import unittest
from unittest import mock

from tests import support
import utils
import lake_temp
import thermostat


class StateFileTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()

    def test_falls_back_to_config_then_file_wins(self):
        support.TEST_CONFIG['lake_temp_buoy_offline'] = True       # where it used to live
        self.assertTrue(utils.getState('lake_temp_buoy_offline'))
        utils.setState('lake_temp_buoy_offline', False)
        self.assertFalse(utils.getState('lake_temp_buoy_offline'))
        self.assertFalse(utils.getState('never_set'))               # default

    def test_written_atomically_and_readable(self):
        utils.setState('lake_calm_in_alarm', True)
        utils.setState('thermostat_away', True)
        with open(utils.STATE_PATH) as f:
            self.assertEqual(json.load(f), {'lake_calm_in_alarm': True, 'thermostat_away': True})
        self.assertFalse(os.path.exists(utils.STATE_PATH + '.tmp'))

    def test_corrupt_file_falls_back(self):
        with open(utils.STATE_PATH, 'w') as f:
            f.write('{half a fi')
        support.TEST_CONFIG['thermostat_out'] = True
        self.assertTrue(utils.getState('thermostat_out'))
        utils.setState('thermostat_out', False)                     # and recovers on the next write
        self.assertFalse(utils.getState('thermostat_out'))


class BuoyAcrossProcessesTest(unittest.TestCase):
    """The daemon bug: another process marking the buoy back online must be seen without a restart."""

    def setUp(self):
        support.reset_config(lake_temp_sensors_disabled=False, lake_temp_sensors={}, wind_speed_sensors={})
        for name in ['writeReadingsToDb']:
            p = mock.patch.object(lake_temp, name)
            p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(lake_temp.utils, 'writeReadingsToRrd', return_value=[])
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(lake_temp, 'getReadings', return_value={'temp_0m': (47.3, 'f')})
        self.get = p.start(); self.addCleanup(p.stop)

    def test_offline_skips_and_external_recovery_is_picked_up(self):
        lake_temp.setBuoyOffline(True)
        self.assertIsNone(lake_temp.process())
        self.get.assert_not_called()
        # Another process (e.g. the old hourly cron check) writes the state file directly.
        with open(utils.STATE_PATH, 'w') as f:
            json.dump({'lake_temp_buoy_offline': False}, f)
        self.assertEqual(lake_temp.process(), {'temp_0m': (47.3, 'f')})

    def test_check_buoy_brings_it_back(self):
        lake_temp.setBuoyOffline(True)
        with mock.patch.object(lake_temp.utils, 'sendAlert') as email:
            lake_temp.checkBuoy()
        self.assertFalse(utils.getState('lake_temp_buoy_offline'))
        email.assert_called_once_with(['Buoy is back! Set to online'], priority='default')


class NothingWritesConfigTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.writes = []
        real_open = builtins.open

        def spy(path, mode='r', *args, **kwargs):
            if any(m in mode for m in 'wax') and str(path).endswith('config.py'):
                self.writes.append(path)
            return real_open(path, mode, *args, **kwargs)
        p = mock.patch('builtins.open', side_effect=spy)
        p.start(); self.addCleanup(p.stop)

    def test_flag_setters_and_toggles(self):
        lake_temp.setBuoyOffline(True)
        lake_temp.setCalmAlarmState(True)
        lake_temp.setGlassAlarmState(True)
        with mock.patch('builtins.print'):
            for script in ['away.py', 'out.py']:
                runpy.run_path(os.path.join(support.ROOT, script))
        self.assertEqual(self.writes, [])
        self.assertTrue(utils.getState('thermostat_away'))
        self.assertTrue(utils.getState('thermostat_out'))


class ThermostatReadsStateTest(unittest.TestCase):
    def test_away_from_state_file(self):
        support.reset_config()
        utils.setState('thermostat_away', True)
        plug = mock.Mock(state='OFF')
        sensor = {'name': 'LR', 'thermostat_enabled': True, 'thermostat_target': 60, 'thermostat_target_away': 45,
                  'thermostat_temp_variance': 4, 'heat_smart_plug_ip': '192.0.2.1'}
        with mock.patch.object(thermostat, 'SmartPlug', return_value=plug):
            thermostat.runThermostat([{'sensor_config': sensor, 'current_temp_f': 50}])
        plug.turn_on.assert_not_called()   # 50 F is warm enough for the 45 F away target


if __name__ == '__main__':
    unittest.main()
