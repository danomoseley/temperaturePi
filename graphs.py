#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Draw the PNG graphs (phone widgets) with `rrdtool graph`.

Every chart comes in four ranges (daily, weekly, monthly, yearly) and two sizes: the plain one and a
large-font _mobile one, e.g. temp_daily_mobile.png. config['png_graphs'] picks which get drawn.
"""
import os
import subprocess
import time

from config import config
import temperature
import utils

DIR = os.path.dirname(os.path.realpath(__file__))

# id, RRD, config section, title, vertical label, legend unit, decimals, extra rrdtool options.
# The lake charts are shared between sites, so their titles leave out the site name.
CHARTS = [
    ('temp', 'temp.rrd', 'temp_sensors', 'Temperature', 'Temperature (°F)', '°', 1, []),
    ('pressure', 'pressure.rrd', 'pressure_sensors', 'Air Pressure', 'Air Pressure (Inches)', '"', 1,
     ['--alt-autoscale', '--alt-y-grid']),
    ('radon', 'radon.rrd', 'radon_sensors', 'Radon', 'Radon (pCi/L)', ' ', 1, ['--alt-autoscale', '--alt-y-grid']),
    ('humidity', 'humidity.rrd', 'humidity_sensors', 'Humidity', 'Relative Humidity (%)', '%%', 1, []),
    ('lake_temp', 'lake_temp.rrd', 'lake_temp_sensors', 'Lake Temperature', 'Temperature (°F)', '°', 1, []),
    ('wind_speed', 'wind_speed.rrd', 'wind_speed_sensors', 'Wind Speed', 'Wind Speed (m/s)', ' ', 1, []),
]
NO_SITE_NAME = ('lake_temp', 'wind_speed')

# file part, rrdtool start, title wording, extra options. Daily labels every 3 hours as 12:00
# (rrdtool's default "Tue 12:00" labels ran into each other on the phone-size graphs).
RANGES = [
    ('daily', '-1d', '%s Last 24 Hours', ['--x-grid', 'HOUR:1:HOUR:3:HOUR:3:0:%H:%M']),
    ('weekly', '-1w', 'Weekly %s', []),
    ('monthly', '-1m', 'Monthly %s', []),
    ('yearly', '-1y', 'Yearly %s', []),
]

# Font points (title, axis, legend, unit), column padding and line width for each size.
SIZES = {
    '': {'title': 12, 'axis': 8, 'legend': 10, 'unit': 8, 'padding': 10, 'line': 2},
    '_mobile': {'title': 30, 'axis': 17, 'legend': 29, 'unit': 20, 'padding': 4, 'line': 8},
}
WIDTH, HEIGHT = 1024, 500
# Characters of legend that fit across the graph at a given legend point size: rrdtool's DejaVu Sans
# Mono is 0.6 em wide at 100 dpi, and the image is about WIDTH + 170 px wide. Red Camp's 44-character
# rows just fit at 29 points; Camp's "Basement Bedroom" rows didn't.
LEGEND_CHAR_PX = 0.6 * 100 / 72


def chartSensors(section):
    """Enabled sensors stored in the RRD, in display order."""
    sensors = config.get(section, {})
    usable = [s for s in sensors.values() if not s.get('disabled', False) and 'rrd_order' in s]
    return sorted(usable, key=lambda s: s.get('display_order') or 999)


def legendFont(points, row_chars):
    """The legend point size, shrunk if needed so the widest row (long sensor names) fits."""
    usable_px = WIDTH + 170 - points * 3.6 - 10   # the legend starts ~3.6 points in (the color box)
    while points > 6 and row_chars * points * LEGEND_CHAR_PX > usable_px:
        points -= 1
    return points


def escape(text):
    return text.replace(':', '\\:')


def graphCommand(path, chart, range_part, size_part, sensors, footer_extra=''):
    """The rrdtool graph argument list for one PNG."""
    chart_id, rrd, _, title, label, unit, decimals, chart_options = chart
    _, start, title_format, range_options = next(r for r in RANGES if r[0] == range_part)
    size = SIZES[size_part]
    rrd_path = os.path.join(DIR, 'database', rrd)

    graph_title = title_format % title
    site = config.get('site_display_name')
    if site and chart_id not in NO_SITE_NAME:
        graph_title = '%s %s' % (site, graph_title)

    padding = size['padding']
    name_width = max(len(s['name']) for s in sensors) + 2
    header = 'NOW'.rjust(padding + 3) + 'MIN'.rjust(padding + 4) + 'MAX'.rjust(padding + 3) + 'AVG'.rjust(padding + 4)
    legend = legendFont(size['legend'], name_width + len(header))

    command = ['rrdtool', 'graph', path, '-w', str(WIDTH), '-h', str(HEIGHT), '-a', 'PNG',
               '--title', graph_title,
               '--font', 'TITLE:%d:' % size['title'], '--font', 'AXIS:%d:' % size['axis'],
               '--font', 'LEGEND:%d:' % legend, '--font', 'UNIT:%d:' % size['unit'],
               '--slope-mode', '--start', start, '--end', 'now', '--vertical-label', label]
    command += chart_options + range_options
    command.append('COMMENT:%s\\n' % header.rjust(len(header) + name_width))
    number = '%%%d.%dlf%s' % (padding, decimals, unit)
    for s in sensors:
        ds = s['ds_name']
        command += ['DEF:%s=%s:%s:AVERAGE' % (ds, rrd_path, ds),
                    'LINE%d:%s%s:%s' % (size['line'], ds, s.get('color', '#000000'),
                                        escape((s['name'] + ':').ljust(name_width))),
                    'GPRINT:%s:LAST:%s' % (ds, number), 'GPRINT:%s:MIN:%s' % (ds, number),
                    'GPRINT:%s:MAX:%s' % (ds, number), 'GPRINT:%s:AVERAGE:%s\\n' % (ds, number)]
    stamp = subprocess.run(['date', '+%m/%d/%y %l:%M %p'], capture_output=True, text=True).stdout.strip()
    command += ['COMMENT:\\n', 'COMMENT:%s' % escape(stamp + footer_extra)]
    return command


def footerExtra():
    """Notes after the time on the daily temperature graphs."""
    extra = ''
    if utils.getState("thermostat_away", False):
        extra += ' | AWAY'
    if utils.getState("thermostat_out", False):
        extra += ' | OUT'
    if config.get("daily_basement_heat_cost", False):
        minutes = temperature.getCurrentDailyHeatingMinutes(2)
        extra += ' | $%.2f basement heat' % round((minutes / 60) * 4 * .17758, 2)
    return extra


def createGraphs(daily=True, weekly=False, monthly=False, yearly=False, radon=False, only=None):
    """Draw the PNG graphs into latest_graphs/. only: a set of filenames to draw (None = all)."""
    directory = os.path.join(DIR, 'latest_graphs')
    os.makedirs(directory, exist_ok=True)
    for file in os.listdir(directory):
        file_path = os.path.join(directory, file)
        if os.path.isfile(file_path):
            os.remove(file_path)

    wanted_ranges = {'daily': daily, 'weekly': weekly, 'monthly': monthly, 'yearly': yearly}
    lake_disabled = config.get('lake_temp_sensors_disabled', True)
    overall_tic = time.perf_counter()
    for chart in CHARTS:
        chart_id, rrd, section = chart[0], chart[1], chart[2]
        sensors = chartSensors(section)
        if not sensors or not os.path.isfile(os.path.join(DIR, 'database', rrd)):
            continue
        if chart_id in NO_SITE_NAME and lake_disabled:
            continue
        if chart_id == 'radon' and not radon:
            continue
        for range_part, _, _, _ in RANGES:
            if not wanted_ranges[range_part]:
                continue
            for size_part in SIZES:
                filename = '%s_%s%s.png' % (chart_id, range_part, size_part)
                if only is not None and filename not in only:
                    continue
                extra = footerExtra() if (chart_id, range_part) == ('temp', 'daily') else ''
                command = graphCommand(os.path.join(directory, filename), chart, range_part, size_part,
                                       sensors, extra)
                tic = time.perf_counter()
                result = subprocess.run(command, capture_output=True, text=True)
                if result.returncode != 0:
                    print('%s failed: %s' % (filename, result.stderr.strip()))
                print(f"{filename} took {time.perf_counter() - tic:0.4f} seconds")

    print(f"Graph generation took {time.perf_counter() - overall_tic:0.4f} seconds")


if __name__ == "__main__":
    createGraphs()
