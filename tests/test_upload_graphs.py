import json
import subprocess
import sys
import types
import unittest
from unittest import mock

from tests import support


def import_upload_graphs():
    """Import upload_graphs with its sensor, graph and AWS modules stubbed out."""
    stubs = {name: mock.MagicMock() for name in
             ['temperature', 'lake_temp', 'pressure', 'humidity', 'radon', 'graphs', 'boto3']}
    patcher = mock.patch.dict(sys.modules, stubs)
    patcher.start()
    sys.modules.pop('upload_graphs', None)
    import upload_graphs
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
            mock.patch('os.path.isfile', side_effect=lambda p: p.endswith('temp.rrd')),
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
        output = [c.args[0] for c in printed.call_args_list]
        self.assertIn('MQTT publish failed - 1 - Connection refused', output)

    def test_missing_mosquitto_pub_does_not_stop_the_run(self):
        with mock.patch('subprocess.run', side_effect=FileNotFoundError('mosquitto_pub')), \
             mock.patch('builtins.print'):
            self.process()
        self.stubs['graphs'].createGraphs.assert_called()

    def test_payload_with_quote_is_one_argument(self):
        ok = subprocess.CompletedProcess([], 0, '', '')
        with mock.patch('subprocess.run', return_value=ok) as run, mock.patch('builtins.print'):
            self.process()
        command = run.call_args.args[0]
        self.assertEqual(command[:5], ['/usr/bin/mosquitto_pub', '-t', 'temperaturePi/test_camp/sensors',
                                       '-h', 'broker.invalid'])
        self.assertEqual(json.loads(command[command.index('-m') + 1]),
                         {'temperature': {'well': 40.0, 'note': "it's"}})


if __name__ == '__main__':
    unittest.main()
