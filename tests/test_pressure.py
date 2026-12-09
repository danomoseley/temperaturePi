import unittest
from unittest import mock

from tests import support


class PressureDbTest(unittest.TestCase):
    def test_pressure_is_also_stored_in_the_database(self):
        import pressure
        support.reset_config(pressure_sensors={77: {'name': 'Air Pressure', 'ds_name': 'pressure', 'rrd_order': 1}})
        db = support.fresh_db()
        bmp = mock.MagicMock()
        bmp.Adafruit_BMP280_I2C.return_value.pressure = 1015.92
        with mock.patch.object(pressure, 'adafruit_bmp280', bmp), \
             mock.patch.object(pressure, 'busio', mock.MagicMock()), \
             mock.patch.object(pressure, 'board', mock.MagicMock()), \
             mock.patch.object(pressure, 'getstatusoutput', return_value=(0, '')):
            data, errors = pressure.readPressureSensors()
        self.assertEqual(errors, [])
        rows = db.execute('SELECT s.serial_code, s.name, round(r.value, 2) FROM sensor_readings r '
                          'JOIN sensors s ON s.id = r.sensor_id').fetchall()
        self.assertEqual(rows, [('pressure-pressure', 'Air Pressure', 30.0)])


if __name__ == '__main__':
    unittest.main()
