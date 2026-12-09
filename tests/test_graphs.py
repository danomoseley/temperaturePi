import unittest
from unittest import mock

from tests import support
import graphs


def sensor(name, ds, order=1):
    return {'name': name, 'ds_name': ds, 'rrd_order': order, 'display_order': order, 'color': '#66CCFF'}


class GraphsTest(unittest.TestCase):
    def setUp(self):
        support.reset_config(site_display_name='Camp',
                             temp_sensors={'28-a': sensor('Living Room', 'living_room'),
                                           '28-b': sensor('Outside', 'outside', 2)},
                             lake_temp_sensors={'t': sensor('Surface', 't0')},
                             lake_temp_sensors_disabled=False)
        p = mock.patch.object(graphs.subprocess, 'run',
                              return_value=mock.Mock(returncode=0, stdout='12/09/26 12:00 PM', stderr=''))
        self.run = p.start()
        self.addCleanup(p.stop)

    def command(self, chart_id='temp', range_part='daily', size='_mobile', sensors=None, extra=''):
        chart = next(c for c in graphs.CHARTS if c[0] == chart_id)
        sensors = sensors or graphs.chartSensors(chart[2])
        return graphs.graphCommand('/x/out.png', chart, range_part, size, sensors, extra)

    def option(self, command, name):
        return command[command.index(name) + 1]

    def test_titles_match_the_old_graphs(self):
        self.assertEqual(self.option(self.command(), '--title'), 'Camp Temperature Last 24 Hours')
        self.assertEqual(self.option(self.command(range_part='weekly'), '--title'), 'Camp Weekly Temperature')
        self.assertEqual(self.option(self.command('lake_temp'), '--title'), 'Lake Temperature Last 24 Hours')

    def test_daily_gets_three_hour_labels_only(self):
        self.assertEqual(self.option(self.command(), '--x-grid'), 'HOUR:1:HOUR:3:HOUR:3:0:%H:%M')
        self.assertNotIn('--x-grid', self.command(range_part='monthly'))

    def test_sizes(self):
        mobile, plain = self.command(), self.command(size='')
        self.assertIn('TITLE:30:', mobile)
        self.assertIn('TITLE:12:', plain)
        self.assertTrue(any(a.startswith('LINE8:living_room#66CCFF') for a in mobile))
        self.assertTrue(any(a.startswith('LINE2:living_room#66CCFF') for a in plain))

    def test_legend_font_shrinks_for_long_names(self):
        short = self.command()
        long = self.command(sensors=[sensor('Basement Bedroom', 'bb')])
        self.assertIn('LEGEND:29:', short)
        self.assertTrue(any(a.startswith('LEGEND:') and int(a.split(':')[1]) < 29 for a in long))
        self.assertEqual(graphs.legendFont(29, 44), 29)      # Red Camp's rows fit as they always did

    def test_colons_in_names_and_footer_are_escaped(self):
        c = self.command(sensors=[sensor('A:B', 'ab')], extra=' | $1.00 basement heat')
        self.assertTrue(any(a.startswith('LINE8:ab#66CCFF:A\\:B\\:') for a in c))
        self.assertEqual(c[-1], 'COMMENT:12/09/26 12\\:00 PM | $1.00 basement heat')

    def draw(self, **kw):
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith(('temp.rrd', 'lake_temp.rrd'))), \
             mock.patch('os.makedirs'), mock.patch('os.listdir', return_value=[]), \
             mock.patch.object(graphs, 'footerExtra', return_value=''), mock.patch('builtins.print'):
            graphs.createGraphs(**kw)
        return sorted(c[0][0][2].split('/')[-1] for c in self.run.call_args_list if c[0][0][0] == 'rrdtool')

    def test_only_and_ranges_pick_the_files(self):
        self.assertEqual(self.draw(daily=True, only={'temp_daily_mobile.png'}), ['temp_daily_mobile.png'])
        self.run.reset_mock()
        self.assertEqual(self.draw(daily=False, weekly=True, only=None),
                         ['lake_temp_weekly.png', 'lake_temp_weekly_mobile.png',
                          'temp_weekly.png', 'temp_weekly_mobile.png'])

    def test_lake_disabled_and_missing_rrds_are_skipped(self):
        support.TEST_CONFIG['lake_temp_sensors_disabled'] = True
        support.TEST_CONFIG['humidity_sensors'] = {14: sensor('Living Room', 'living_room')}   # no humidity.rrd
        self.assertEqual(self.draw(daily=True), ['temp_daily.png', 'temp_daily_mobile.png'])

    def test_footer_only_on_daily_temperature(self):
        with mock.patch('os.path.isfile', side_effect=lambda p: p.endswith('temp.rrd')), \
             mock.patch('os.makedirs'), mock.patch('os.listdir', return_value=[]), \
             mock.patch.object(graphs, 'footerExtra', return_value=' | AWAY') as extra, \
             mock.patch('builtins.print'):
            graphs.createGraphs(daily=True, weekly=True)
        comments = {c[0][0][2].split('/')[-1]: c[0][0][-1] for c in self.run.call_args_list if c[0][0][0] == 'rrdtool'}
        self.assertTrue(comments['temp_daily_mobile.png'].endswith('| AWAY'))
        self.assertFalse(comments['temp_weekly.png'].endswith('| AWAY'))


if __name__ == '__main__':
    unittest.main()
