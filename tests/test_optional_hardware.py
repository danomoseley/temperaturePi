"""Sites install only the sensor libraries they use (requirements-optional.txt): every module must
import without them, and say what to install when that sensor is actually configured."""
import importlib.util
import os
import sys
import unittest
from unittest import mock

from tests import support


def load_fresh(name, missing):
    """Import a project module from its file as a new module, with the given libraries missing."""
    spec = importlib.util.spec_from_file_location(name + '_fresh', os.path.join(support.ROOT, name + '.py'))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {m: None for m in missing}):   # None makes `import m` fail
        spec.loader.exec_module(module)
    return module


class OptionalHardwareTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(site_display_name='Camp')

    def test_pressure_without_bmp280(self):
        pressure = load_fresh('pressure', ['board', 'busio', 'adafruit_bmp280'])
        with self.assertRaisesRegex(RuntimeError, 'adafruit-circuitpython-bmp280'):
            pressure.readPressureSensors()

    def test_radon_without_bluepy(self):
        radon = load_fresh('radon', ['bluepy', 'bluepy.btle'])
        with self.assertRaisesRegex(RuntimeError, 'bluepy'):
            radon.readRadonSensors()

    def test_thermostat_without_pyhs100(self):
        thermostat = load_fresh('thermostat', ['pyHS100'])
        self.assertIsNone(thermostat.SmartPlug)

    def test_upload_graphs_imports_without_any_of_them(self):
        missing = ['board', 'busio', 'adafruit_bmp280', 'bluepy', 'bluepy.btle', 'pyHS100']
        saved = {m: sys.modules.pop(m) for m in ['pressure', 'radon', 'thermostat', 'temperature']
                 if m in sys.modules}
        try:
            with mock.patch.dict(sys.modules, {'boto3': mock.MagicMock()}):
                load_fresh('upload_graphs', missing)
        finally:
            for m in ['pressure', 'radon', 'thermostat', 'temperature']:
                sys.modules.pop(m, None)
            sys.modules.update(saved)

    def test_daemon_imports_without_paho(self):
        # paho-mqtt is only for sites with config['mqtt'] (red camp feeding Home Assistant)
        missing = ['paho', 'paho.mqtt', 'paho.mqtt.client', 'board', 'busio', 'adafruit_bmp280',
                   'bluepy', 'bluepy.btle', 'pyHS100']
        names = ['pressure', 'radon', 'thermostat', 'temperature', 'upload_graphs', 'mqtt_client']
        saved = {m: sys.modules.pop(m) for m in names if m in sys.modules}
        try:
            with mock.patch.dict(sys.modules, {'boto3': mock.MagicMock()}):
                load_fresh('temperaturepi_daemon', missing)
        finally:
            for m in names:
                sys.modules.pop(m, None)
            sys.modules.update(saved)


class GraphsWithFewSensorsTest(unittest.TestCase):
    """Camp has no radon section and quest no pressure, wind or radon: the PNG step must still run
    (Dec 7 2026: KeyError 'radon_sensors' stopped camp's first run on the new code)."""
    def test_create_graphs_without_optional_sections(self):
        import graphs
        support.reset_config(site_display_name='Quest')
        for key in ['humidity_sensors', 'pressure_sensors', 'radon_sensors', 'lake_temp_sensors',
                    'wind_speed_sensors']:
            support.TEST_CONFIG.pop(key, None)
        for sensor in support.TEST_CONFIG['temp_sensors'].values():
            sensor.setdefault('color', '#123456')   # real configs give every graphed sensor a color
        ok = mock.Mock(returncode=0, stdout='12/09/26 12:00 PM', stderr='')
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith('temp.rrd')), \
             mock.patch('os.makedirs'), mock.patch('os.listdir', return_value=[]), \
             mock.patch.object(graphs.subprocess, 'run', return_value=ok) as run, mock.patch('builtins.print'):
            graphs.createGraphs(daily=True)
        graph_calls = [c[0][0] for c in run.call_args_list if c[0][0][0] == 'rrdtool']
        self.assertTrue(graph_calls)
        self.assertTrue(all('temp.rrd' in ' '.join(c) for c in graph_calls))


if __name__ == '__main__':
    unittest.main()
