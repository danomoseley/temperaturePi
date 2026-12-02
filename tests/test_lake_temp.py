import os
import unittest
import urllib.error
from unittest import mock

from tests import support
import lake_temp

with open(os.path.join(support.ROOT, 'tests', 'fixtures', 'buoy.html')) as f:
    BUOY_PAGE = f.read()   # the real buoy page, saved 2026-12-02


class LakeReadingsTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        p = mock.patch.object(lake_temp, 'setBuoyOffline')   # it rewrites config.py
        self.offline = p.start()
        self.addCleanup(p.stop)

    def test_parses_data_rows_only(self):
        rows = lake_temp.parseRows(BUOY_PAGE)
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[0], ['Temp_0m', '8.53', 'C'])   # header rows (class=site/time) skipped

    def test_readings_converted_like_before(self):
        with mock.patch.object(lake_temp, 'fetchPage', return_value=BUOY_PAGE):
            r = lake_temp.getReadings()
        self.assertEqual(r['temp_0m'], (47.3, 'f'))         # 8.53 C, floored to 0.1 F
        self.assertEqual(r['wind_speed'], (1.1, 'm/s'))
        self.assertEqual(r['wind_speed_knots'], (2.2, 'knots'))
        self.assertEqual(len(r), 24)

    def test_error_state_sets_buoy_offline(self):
        page = BUOY_PAGE.replace('<td class="value">8.53</td>', '<td class="value">-100000.00</td>')
        with mock.patch.object(lake_temp, 'fetchPage', return_value=page):
            with self.assertRaises(lake_temp.BuoyOfflineError):
                lake_temp.getReadings()
        self.offline.assert_called_with(True)

    def test_network_failure_sets_buoy_offline(self):
        for error in [urllib.error.URLError('down'), TimeoutError(), ConnectionResetError()]:
            with mock.patch.object(lake_temp, 'fetchPage', side_effect=error):
                with self.assertRaises(lake_temp.BuoyOfflineError):
                    lake_temp.getReadings()
        self.assertEqual(self.offline.call_count, 3)


if __name__ == '__main__':
    unittest.main()
