import unittest
from unittest import mock

from tests import support
import thermostat


class FakePlug:
    def __init__(self, state):
        # Build the string at runtime, the way a value from the network is: it is equal to
        # 'OFF' but not the same object, which is what broke the old `is 'OFF'` checks.
        self.state = ''.join(list(state))
        self.turn_on = mock.Mock()
        self.turn_off = mock.Mock()


class HeatThermostatTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(thermostat_out=False, thermostat_away=False)

    def run_with(self, temp_f, plug_state):
        plug = FakePlug(plug_state)
        sensor = {'name': 'Living Room', 'thermostat_enabled': True, 'thermostat_target': 50,
                  'thermostat_temp_variance': 4, 'heat_smart_plug_ip': '192.0.2.1'}
        with mock.patch.object(thermostat, 'SmartPlug', return_value=plug):
            thermostat.runThermostat([{'sensor_config': sensor, 'current_temp_f': temp_f}])
        return plug

    def test_cold_turns_heater_on(self):
        plug = self.run_with(47, 'OFF')
        plug.turn_on.assert_called_once()

    def test_warm_turns_heater_off(self):
        plug = self.run_with(53, 'ON')
        plug.turn_off.assert_called_once()

    def test_in_band_leaves_heater_alone(self):
        plug = self.run_with(50, 'ON')
        plug.turn_on.assert_not_called()
        plug.turn_off.assert_not_called()


if __name__ == '__main__':
    unittest.main()
