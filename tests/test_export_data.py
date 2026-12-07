import gzip
import json
import unittest
from unittest import mock

from tests import support
import export_data

TEMP = export_data.CHARTS[0]


def xport_output(start, step, rows):
    return {'meta': {'start': start, 'step': step, 'legend': ['a', 'b']}, 'data': rows}


class ChartSensorsTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(site_display_name='Red Camp')

    def test_display_order_and_skips_stove_and_disabled(self):
        support.TEST_CONFIG['temp_sensors']['28-bedroom']['disabled'] = True
        names = [s['name'] for s in export_data.chartSensors(TEMP)]
        # Woodstove has no rrd_order (not in temp.rrd); bedroom is disabled.
        self.assertEqual(names, ['Well Pipe', 'Cellar'])

    def test_lake_and_radon_switches(self):
        support.TEST_CONFIG.update(lake_temp_sensors_disabled=True, radon_sensors_disabled=True,
                                   lake_temp_sensors={'t': {'name': 'Surface', 'ds_name': 't0', 'rrd_order': 1}},
                                   radon_sensors={1: {'name': 'Basement', 'ds_name': 'b', 'rrd_order': 1}})
        with mock.patch('os.path.isfile', return_value=True):
            ids = [c['id'] for c in export_data.enabledCharts()]
        self.assertEqual(ids, ['temp'])

    def test_missing_rrd_skips_chart(self):
        with mock.patch('os.path.isfile', return_value=False):
            self.assertEqual(export_data.enabledCharts(), [])


class BuildChartDataTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(site_display_name='Red Camp')
        self.sensors = export_data.chartSensors(TEMP)[:2]

    def test_columns_rounding_and_nulls(self):
        xp = xport_output(1000, 300, [[40.04, 65.0], [None, 64.96], [float('nan'), None]])
        d = export_data.buildChartData(TEMP, 'day', self.sensors, xp, now=2000)
        self.assertEqual([s['name'] for s in d['series']], ['Well Pipe', 'Bedroom'])
        self.assertEqual(d['series'][0]['values'], [40.0, None, None])
        self.assertEqual(d['series'][1]['values'], [65.0, 65.0, None])
        self.assertEqual((d['start'], d['step'], d['generated'], d['title']), (1000, 300, 2000, 'Temperature'))

    def test_no_data_rows(self):
        lake = next(c for c in export_data.CHARTS if c['id'] == 'lake_temp')
        d = export_data.buildChartData(lake, 'day', self.sensors, xport_output(0, 300, []))
        self.assertEqual([s['values'] for s in d['series']], [[], []])

    def test_pressure_keeps_two_decimals(self):
        pressure = next(c for c in export_data.CHARTS if c['id'] == 'pressure')
        d = export_data.buildChartData(pressure, 'day', self.sensors[:1], xport_output(0, 300, [[28.91234, 0]]))
        self.assertEqual(d['series'][0]['values'], [28.91])


class ExportAndUploadTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(site_display_name='Red Camp')

    def test_xport_command_and_files(self):
        out = json.dumps(xport_output(1000, 300, [[40.0, 65.0, 50.0]]))
        done = mock.Mock(returncode=0, stdout=out, stderr='')
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith('temp.rrd')), \
             mock.patch('subprocess.run', return_value=done) as run:
            files, errors = export_data.exportData(['day', 'year'])
        self.assertEqual(errors, [])
        self.assertEqual(sorted(files), ['charts.json', 'temp_day.json', 'temp_year.json'])
        self.assertEqual(files['charts.json'], {'charts': ['temp']})
        command = run.call_args_list[0].args[0]
        self.assertEqual(command[:7], ['rrdtool', 'xport', '--json', '--start', '-1d', '--end', 'now'])
        self.assertIn('XPORT:well:well', command)

    def test_linked_chart_listed_with_source_not_exported(self):
        # camp/quest draw red camp's lake chart: listed in page order with its source URL, never
        # exported locally (even if a lake_temp.rrd is lying around), so the buoy isn't read here.
        support.TEST_CONFIG.update(linked_charts={'lake_temp': 'https://redcamp.example.com/data',
                                                  'bogus': 'https://x/', 'humidity': 'http://insecure/'},
                                   lake_temp_sensors_disabled=False,
                                   lake_temp_sensors={'t': {'name': 'Surface', 'ds_name': 't0', 'rrd_order': 1}})
        out = json.dumps(xport_output(1000, 300, [[40.0, 65.0, 50.0]]))
        done = mock.Mock(returncode=0, stdout=out, stderr='')
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith(('temp.rrd', 'lake_temp.rrd'))), \
             mock.patch('subprocess.run', return_value=done) as run:
            files, errors = export_data.exportData(['day'])
        self.assertEqual(errors, [])
        self.assertEqual(files['charts.json'], {'charts': ['temp', 'lake_temp'],
                                                'sources': {'lake_temp': 'https://redcamp.example.com/data/'}})
        self.assertEqual(sorted(files), ['charts.json', 'temp_day.json'])
        self.assertTrue(all('lake_temp.rrd' not in ' '.join(c.args[0]) for c in run.call_args_list))

    def test_failed_xport_is_an_error_not_a_crash(self):
        failed = mock.Mock(returncode=1, stdout='', stderr="ERROR: No DS called 'x'")
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith('temp.rrd')), \
             mock.patch('subprocess.run', return_value=failed):
            files, errors = export_data.exportData(['day'])
        self.assertEqual(list(files), ['charts.json'])
        self.assertIn("No DS called 'x'", errors[0])

    def test_upload_gzipped_with_short_cache(self):
        s3 = mock.Mock()
        errors = export_data.uploadData({'temp_day.json': {'id': 'temp'}}, s3, 'bucket')
        self.assertEqual(errors, [])
        kw = s3.put_object.call_args.kwargs
        self.assertEqual((kw['Key'], kw['ContentEncoding'], kw['CacheControl'], kw['ContentType']),
                         ('data/temp_day.json', 'gzip', 'max-age=60', 'application/json'))
        self.assertEqual(json.loads(gzip.decompress(kw['Body'])), {'id': 'temp'})

    def test_s3_prefix(self):
        for configured, expected in [(None, ''), ('', ''), ('quest', 'quest/'), ('/quest/', 'quest/')]:
            support.reset_config()
            if configured is not None:
                support.TEST_CONFIG['s3_prefix'] = configured
            self.assertEqual(export_data.s3Prefix(), expected)
            s3 = mock.Mock()
            export_data.uploadData({'charts.json': {}}, s3, 'bucket')
            self.assertEqual(s3.put_object.call_args.kwargs['Key'], expected + 'data/charts.json')

    def test_upload_failure_reported(self):
        s3 = mock.Mock()
        s3.put_object.side_effect = OSError('offline')
        self.assertIn('offline', export_data.uploadData({'a.json': {}}, s3, 'bucket')[0])


if __name__ == '__main__':
    unittest.main()
