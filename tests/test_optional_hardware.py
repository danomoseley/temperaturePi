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


if __name__ == '__main__':
    unittest.main()
