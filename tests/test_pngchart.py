import os
import sys
import tempfile
import unittest
from unittest import mock

from tests import support

try:
    from PIL import Image
    import pngchart
except ImportError:   # a Pi without Pillow uses the rrdtool fallback (tests/test_upload_graphs.py)
    pngchart = None


def chart(names=('Living Room',), values=None, range_name='day', unit='°', decimals=1):
    values = values or [[60.0 + i * 0.1 for i in range(288)] for _ in names]
    return {'id': 'temp', 'range': range_name, 'title': 'Temperature', 'label': 'Temperature (°F)',
            'unit': unit, 'decimals': decimals, 'start': 1796740500, 'step': 300, 'generated': 1796826600,
            'series': [{'name': n, 'color': '#66CCFF', 'values': v} for n, v in zip(names, values)]}


@unittest.skipIf(pngchart is None, 'Pillow not installed')
class PngChartTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(self.dir, f)) for f in os.listdir(self.dir)])

    def render(self, data, mobile=True, **kw):
        path = os.path.join(self.dir, 'out.png')
        pngchart.render(data, path, mobile=mobile, now=1796826600, **kw)
        return Image.open(path)

    def test_parse_filename(self):
        self.assertEqual(pngchart.parseFilename('temp_daily_mobile.png'), ('temp', 'day', True))
        self.assertEqual(pngchart.parseFilename('lake_temp_yearly.png'), ('lake_temp', 'year', False))
        self.assertIsNone(pngchart.parseFilename('temp.png'))
        self.assertIsNone(pngchart.parseFilename('temp_daily.jpg'))

    def test_titles_match_graphs_py(self):
        self.assertEqual(pngchart.graphTitle('temp', 'Temperature', 'day', 'Red Camp'),
                         'Red Camp Temperature Last 24 Hours')
        self.assertEqual(pngchart.graphTitle('humidity', 'Humidity', 'week', 'Camp'), 'Camp Weekly Humidity')
        self.assertEqual(pngchart.graphTitle('lake_temp', 'Lake Temperature', 'day', 'Red Camp'),
                         'Lake Temperature Last 24 Hours')

    def test_y_scale_is_whole_steps_around_the_data(self):
        low, high, step = pngchart.yScale([31.4, 78.5])
        self.assertEqual((low, high, step), (30, 80, 10))
        low, high, step = pngchart.yScale([29.91, 30.07])
        self.assertTrue(low <= 29.91 and high >= 30.07 and step < 0.1)
        self.assertEqual(pngchart.yScale([]), (0, 1, 0.2))
        low, high, _ = pngchart.yScale([50.0, 50.0])
        self.assertTrue(low < 50 < high)

    def test_stats_skip_missing_readings(self):
        self.assertEqual(pngchart.stats([None, 1.0, 3.0, None]), (3.0, 1.0, 3.0, 2.0))
        self.assertIsNone(pngchart.stats([None, None]))

    def test_mobile_png_is_widget_sized_and_grows_with_sensors(self):
        one = self.render(chart())
        six = self.render(chart(names=['S%d' % i for i in range(6)]))
        self.assertTrue(1150 < one.width < 1250)
        self.assertEqual(one.width, six.width)
        self.assertGreater(six.height, one.height)
        self.assertGreater(self.render(chart(), mobile=True).width, self.render(chart(), mobile=False).width)

    def test_long_names_shrink_the_legend_instead_of_running_off(self):
        # Camp's "Basement Bedroom" pushed rrdtool's AVG column past the edge.
        long = self.render(chart(names=['Basement Bedroom Extra Long Name']))
        pixels = long.load()
        right_edge = [pixels[long.width - 8, y] for y in range(long.height - 200, long.height - 10)]
        self.assertTrue(all(p == pngchart.BACK for p in right_edge))

    def test_gaps_and_missing_series_do_not_crash(self):
        values = [[None] * 100 + [55.0] + [None] * 10 + [56.0 + i * 0.01 for i in range(177)]]
        self.render(chart(values=values))
        self.render(chart(values=[[None] * 288]))            # sensor down all day
        self.render(chart(values=[[]]))                       # nothing exported
        for r in ('week', 'month', 'year'):
            self.render(chart(range_name=r))

    def test_footer_extra_is_drawn(self):
        plain = self.render(chart())
        noted = self.render(chart(), footer_extra=' | AWAY')
        self.assertNotEqual(list(plain.getdata()), list(noted.getdata()))


@unittest.skipIf(pngchart is None, 'Pillow not installed')
class DrawPngGraphsTest(unittest.TestCase):
    def setUp(self):
        from tests.test_upload_graphs import import_upload_graphs
        support.reset_config(s3_bucket='bucket', site_display_name='Camp')
        self.ug, self.stubs, patcher = import_upload_graphs(pillow=True)
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, 'upload_graphs', None)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(self.dir, f)) for f in os.listdir(self.dir)])
        self.data = {'charts.json': {'charts': ['temp']}, 'temp_day.json': chart(),
                     'temp_week.json': chart(range_name='week')}

    def test_list_draws_only_those_files(self):
        with mock.patch.object(self.ug, 'footerExtra', return_value=''):
            drawn, errors = self.ug.drawPngGraphs(self.dir, self.data, {'temp_daily_mobile.png'})
        self.assertEqual((drawn, errors), (['temp_daily_mobile.png'], []))
        self.assertEqual(os.listdir(self.dir), ['temp_daily_mobile.png'])

    def test_range_not_exported_this_run_is_skipped_quietly(self):
        drawn, errors = self.ug.drawPngGraphs(self.dir, self.data, {'temp_monthly_mobile.png', 'humidity_daily.png'})
        self.assertEqual((drawn, errors), ([], []))

    def test_bad_filename_is_reported(self):
        drawn, errors = self.ug.drawPngGraphs(self.dir, self.data, {'temperature.png'})
        self.assertEqual(drawn, [])
        self.assertIn('temperature.png', errors[0])

    def test_true_draws_every_exported_chart_both_sizes(self):
        with mock.patch.object(self.ug, 'footerExtra', return_value=''):
            drawn, errors = self.ug.drawPngGraphs(self.dir, self.data, None)
        self.assertEqual(sorted(drawn), ['temp_daily.png', 'temp_daily_mobile.png',
                                         'temp_weekly.png', 'temp_weekly_mobile.png'])

    def test_footer_extras_only_on_daily_temperature(self):
        with mock.patch.object(self.ug, 'footerExtra', return_value=' | AWAY') as extra, \
             mock.patch.object(self.ug.pngchart, 'render') as render:
            self.ug.drawPngGraphs(self.dir, self.data, {'temp_daily_mobile.png', 'temp_weekly.png'})
        notes = {os.path.basename(c[0][1]): c[1]['footer_extra'] for c in render.call_args_list}
        self.assertEqual(notes, {'temp_daily_mobile.png': ' | AWAY', 'temp_weekly.png': ''})
        self.assertEqual(render.call_args_list[0][1]['title'].split(' ')[0], 'Camp')

    def test_run_draws_and_uploads_with_pillow(self):
        support.TEST_CONFIG['png_graphs'] = ['temp_daily_mobile.png']
        self.stubs['export_data'].exportData.return_value = (self.data, [])
        join = os.path.join
        with mock.patch.object(self.ug, 'footerExtra', return_value=''), \
             mock.patch('os.path.isfile', return_value=False), mock.patch('builtins.print'), \
             mock.patch.object(self.ug.os.path, 'join',
                               side_effect=lambda *p: self.dir if p[-1] == 'latest_graphs' else join(*p)):
            self.ug.process(create_weekly=False, create_monthly=False, create_yearly=False,
                            process_radon_sensors=False)
        self.stubs['graphs'].createGraphs.assert_not_called()
        client = self.stubs['boto3'].client.return_value
        self.assertEqual(client.upload_file.call_args[0][1:], ('bucket', 'latest_graphs/temp_daily_mobile.png'))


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
