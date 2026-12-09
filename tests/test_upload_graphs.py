import json
import os
import subprocess
import sys
import types
import unittest
from unittest import mock

from tests import support


def import_upload_graphs(pillow=False):
    """Import upload_graphs with its sensor, graph and AWS modules stubbed out. pillow=False tests the
    rrdtool fallback (graphs.py), as on a Pi without Pillow; True keeps the real pngchart."""
    stubs = {name: mock.MagicMock() for name in
             ['temperature', 'lake_temp', 'pressure', 'humidity', 'radon', 'graphs', 'boto3', 'export_data']}
    stubs['export_data'].exportData.return_value = ({}, [])
    stubs['export_data'].uploadData.return_value = []
    stubs['export_data'].s3Prefix.return_value = ''
    patcher = mock.patch.dict(sys.modules, stubs)
    patcher.start()
    sys.modules.pop('upload_graphs', None)
    import upload_graphs
    if not pillow:
        upload_graphs.pngchart = None
    return upload_graphs, stubs, patcher


class MqttPublishTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(mqtt={'host': 'broker.invalid'}, s3_bucket='bucket')
        self.ug, self.stubs, patcher = import_upload_graphs()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, 'upload_graphs', None)
        # Pretend temp.rrd exists so temperature.process() runs; no other sensors or graph files.
        self.stubs['temperature'].process.return_value = {'well': 40.0, 'note': "it's"}
        for p in [
            mock.patch('os.path.isfile', side_effect=lambda p: os.path.basename(p) == 'temp.rrd'),
            mock.patch('os.listdir', return_value=[]),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def process(self):
        self.ug.process(create_weekly=False, create_monthly=False, create_yearly=False,
                        process_radon_sensors=False)

    def test_failed_publish_does_not_stop_the_run(self):
        failed = subprocess.CompletedProcess([], 1, '', 'Connection refused')
        with mock.patch('subprocess.run', return_value=failed), mock.patch('builtins.print') as printed:
            self.process()
        self.stubs['graphs'].createGraphs.assert_called()
        output = [c[0][0] for c in printed.call_args_list]
        self.assertIn('MQTT publish failed - 1 - Connection refused', output)

    def test_missing_mosquitto_pub_does_not_stop_the_run(self):
        with mock.patch('subprocess.run', side_effect=FileNotFoundError('mosquitto_pub')), \
             mock.patch('builtins.print'):
            self.process()
        self.stubs['graphs'].createGraphs.assert_called()

    def test_daemon_publish_function_used_instead_of_mosquitto_pub(self):
        published = []
        with mock.patch('subprocess.run') as run, mock.patch('builtins.print'):
            self.ug.process(create_weekly=False, create_monthly=False, create_yearly=False,
                            process_radon_sensors=False, s3=mock.Mock(),
                            publish=lambda t, p: published.append((t, p)) or True)
        run.assert_not_called()
        self.assertEqual(published[0][0], 'temperaturePi/test_camp/sensors')
        self.stubs['boto3'].client.assert_not_called()   # the daemon's client was used

    def test_daemon_publish_failure_does_not_stop_the_run(self):
        with mock.patch('builtins.print') as printed:
            self.ug.process(create_weekly=False, create_monthly=False, create_yearly=False,
                            process_radon_sensors=False, s3=mock.Mock(), publish=lambda t, p: False)
        self.stubs['graphs'].createGraphs.assert_called()
        self.assertIn('MQTT publish failed - not connected to broker.invalid',
                      [c[0][0] for c in printed.call_args_list])

    def test_payload_with_quote_is_one_argument(self):
        ok = subprocess.CompletedProcess([], 0, '', '')
        with mock.patch('subprocess.run', return_value=ok) as run, mock.patch('builtins.print'):
            self.process()
        command = run.call_args[0][0]
        self.assertEqual(command[:5], ['/usr/bin/mosquitto_pub', '-t', 'temperaturePi/test_camp/sensors',
                                       '-h', 'broker.invalid'])
        self.assertEqual(json.loads(command[command.index('-m') + 1]),
                         {'temperature': {'well': 40.0, 'note': "it's"}})

    def test_lake_readings_included_after_lake_runs(self):
        self.stubs['lake_temp'].process.return_value = {'temp_0m': (41.2, 'f'), 'windsp': (3.1, 'm/s')}
        ok = subprocess.CompletedProcess([], 0, '', '')
        with mock.patch('os.path.isfile', side_effect=lambda p: os.path.basename(p) in ('temp.rrd', 'lake_temp.rrd')), \
             mock.patch('subprocess.run', return_value=ok) as run, mock.patch('builtins.print'):
            self.process()
        command = run.call_args[0][0]
        payload = json.loads(command[command.index('-m') + 1])
        self.assertEqual(payload['lake'], {'temp_0m': [41.2, 'f'], 'windsp': [3.1, 'm/s']})

    def test_unserializable_payload_does_not_stop_the_run(self):
        self.stubs['temperature'].process.return_value = {'bad': object()}
        with mock.patch('subprocess.run') as run, mock.patch('builtins.print'):
            self.process()
        run.assert_not_called()
        self.stubs['graphs'].createGraphs.assert_called()

    def test_radon_disabled_in_config(self):
        support.TEST_CONFIG['radon_sensors_disabled'] = True
        with mock.patch('os.path.isfile', return_value=True), \
             mock.patch('subprocess.run'), mock.patch('builtins.print'):
            self.ug.process(create_weekly=False, create_monthly=False, create_yearly=False,
                            process_radon_sensors=True)
        self.stubs['radon'].process.assert_not_called()
        self.stubs['graphs'].createGraphs.assert_called_with(daily=True, radon=False, only=None)


class DataAndPngTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(s3_bucket='bucket')
        self.ug, self.stubs, patcher = import_upload_graphs()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, 'upload_graphs', None)
        for p in [mock.patch('os.path.isfile', return_value=False), mock.patch('os.listdir', return_value=[]),
                  mock.patch('builtins.print')]:
            p.start()
            self.addCleanup(p.stop)

    def run_at(self, hour, minute):
        from datetime import datetime
        with mock.patch.object(self.ug, 'datetime', wraps=self.ug.datetime) as dt:
            dt.now.return_value = datetime(2026, 12, 2, hour, minute)
            self.ug.process()

    def exported_ranges(self):
        return self.stubs['export_data'].exportData.call_args[0][0]

    def test_daily_data_every_run(self):
        self.run_at(14, 20)
        self.assertEqual(self.exported_ranges(), ['day'])

    def test_slow_ranges_follow_schedule(self):
        self.run_at(14, 0)
        self.assertEqual(self.exported_ranges(), ['day', 'week'])
        self.run_at(3, 10)
        self.assertEqual(self.exported_ranges(), ['day', 'year'])

    def test_export_errors_do_not_stop_pngs(self):
        self.stubs['export_data'].exportData.return_value = ({}, ['temp day export failed: boom'])
        self.run_at(14, 20)
        self.stubs['graphs'].createGraphs.assert_called()

    def test_png_graphs_list_limits_drawing(self):
        support.TEST_CONFIG['png_graphs'] = ['temp_daily.png']
        self.run_at(14, 20)
        self.stubs['graphs'].createGraphs.assert_called_with(daily=True, radon=False, only={'temp_daily.png'})

    def test_one_s3_client_for_data_and_pngs(self):
        self.stubs['graphs'].createGraphs.side_effect = None
        with mock.patch('os.listdir', return_value=['temp_daily_mobile.png']):
            self.run_at(14, 20)
        boto3 = self.stubs['boto3']
        boto3.client.assert_called_once_with('s3')
        boto3.resource.assert_not_called()
        client = boto3.client.return_value
        self.assertIs(self.stubs['export_data'].uploadData.call_args[0][1], client)
        self.assertEqual(client.upload_file.call_args[0][1:], ('bucket', 'latest_graphs/temp_daily_mobile.png'))

    def test_png_graphs_list_limits_uploads(self):
        # PNGs left in latest_graphs/ from when more were drawn aren't uploaded
        support.TEST_CONFIG['png_graphs'] = ['temp_daily_mobile.png']
        self.stubs['graphs'].createGraphs.side_effect = None
        with mock.patch('os.listdir', return_value=['temp_weekly.png', 'temp_daily_mobile.png']):
            self.run_at(14, 20)
        uploaded = [c[0][2] for c in self.stubs['boto3'].client.return_value.upload_file.call_args_list]
        self.assertEqual(uploaded, ['latest_graphs/temp_daily_mobile.png'])

    def test_png_graphs_true_uploads_everything(self):
        support.TEST_CONFIG['png_graphs'] = True
        self.stubs['graphs'].createGraphs.side_effect = None
        with mock.patch('os.listdir', return_value=['temp_weekly.png', 'temp_daily_mobile.png']):
            self.run_at(14, 20)
        uploaded = [c[0][2] for c in self.stubs['boto3'].client.return_value.upload_file.call_args_list]
        self.assertEqual(sorted(uploaded), ['latest_graphs/temp_daily_mobile.png', 'latest_graphs/temp_weekly.png'])

    def test_png_graphs_false_draws_nothing(self):
        support.TEST_CONFIG['png_graphs'] = False
        self.run_at(14, 0)
        self.stubs['graphs'].createGraphs.assert_not_called()
        self.stubs['export_data'].exportData.assert_called()


class GraphScheduleTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.ug, _, patcher = import_upload_graphs()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, 'upload_graphs', None)

    def day_of_runs(self):
        """(weekly, monthly, yearly) for every 5-minute cron run in one day."""
        from datetime import datetime, timedelta
        start = datetime(2026, 12, 2)
        return [self.ug.graphSchedule(start + timedelta(minutes=5 * i)) for i in range(288)]

    def test_runs_per_day(self):
        runs = self.day_of_runs()
        self.assertEqual(sum(r[0] for r in runs), 24)  # weekly hourly
        self.assertEqual(sum(r[1] for r in runs), 24)  # monthly hourly
        self.assertEqual(sum(r[2] for r in runs), 1)   # yearly daily

    def test_no_run_draws_two_sets(self):
        self.assertTrue(all(sum(r) <= 1 for r in self.day_of_runs()))

    def test_late_cron_start_still_in_slot(self):
        from datetime import datetime
        # cron fires on the 5-minute mark, but a slow start can land a few minutes late.
        self.assertEqual(self.ug.graphSchedule(datetime(2026, 12, 2, 3, 13, 59)), (False, False, True))
        self.assertEqual(self.ug.graphSchedule(datetime(2026, 12, 2, 14, 4, 59)), (True, False, False))


if __name__ == '__main__':
    unittest.main()
