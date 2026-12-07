#!/usr/bin/env python3
"""Export chart data from the RRDs as JSON for the browser-drawn charts (site/index.html).

One file per chart and range, e.g. data/temp_day.json, uploaded to S3 gzipped. Each file has
everything the page needs to draw that chart: titles, units, sensor names/colors and the values.
`rrdtool xport` takes ~0.4 s per file on a Pi 1, versus ~5 s to draw one PNG.
"""
import gzip
import json
import os
import subprocess
import time

from config import config

DIR = os.path.dirname(os.path.realpath(__file__))

# In page order.
CHARTS = [
    {'id': 'temp', 'rrd': 'temp.rrd', 'sensors': 'temp_sensors', 'title': 'Temperature',
     'label': 'Temperature (°F)', 'unit': '°', 'decimals': 1},
    {'id': 'lake_temp', 'rrd': 'lake_temp.rrd', 'sensors': 'lake_temp_sensors', 'title': 'Lake Temperature',
     'label': 'Temperature (°F)', 'unit': '°', 'decimals': 1, 'lake': True},
    {'id': 'humidity', 'rrd': 'humidity.rrd', 'sensors': 'humidity_sensors', 'title': 'Humidity',
     'label': 'Relative Humidity (%)', 'unit': '%', 'decimals': 1},
    {'id': 'wind_speed', 'rrd': 'wind_speed.rrd', 'sensors': 'wind_speed_sensors', 'title': 'Wind Speed',
     'label': 'Wind Speed (m/s)', 'unit': ' m/s', 'decimals': 1, 'lake': True},
    {'id': 'pressure', 'rrd': 'pressure.rrd', 'sensors': 'pressure_sensors', 'title': 'Air Pressure',
     'label': 'Air Pressure (Inches)', 'unit': '"', 'decimals': 2},
    {'id': 'radon', 'rrd': 'radon.rrd', 'sensors': 'radon_sensors', 'title': 'Radon',
     'label': 'Radon (pCi/L)', 'unit': ' pCi/L', 'decimals': 1, 'radon': True},
]

RANGES = {'day': '-1d', 'week': '-1w', 'month': '-1m', 'year': '-1y'}


def chartSensors(chart):
    """The chart's sensors in display order: enabled and stored in the RRD."""
    sensors = config.get(chart['sensors'], {})
    usable = [s for s in sensors.values() if not s.get('disabled', False) and 'rrd_order' in s]
    return sorted(usable, key=lambda s: s.get('display_order') or 999)


def enabledCharts():
    charts = []
    for chart in CHARTS:
        if chart.get('lake') and config.get('lake_temp_sensors_disabled', True):
            continue
        if chart.get('radon') and config.get('radon_sensors_disabled', False):
            continue
        if not os.path.isfile(os.path.join(DIR, 'database', chart['rrd'])) or not chartSensors(chart):
            continue
        charts.append(chart)
    return charts


def xport(rrd_path, ds_names, start):
    """Run rrdtool xport and return its parsed JSON. The first row is at meta.start."""
    command = ['rrdtool', 'xport', '--json', '--start', start, '--end', 'now']
    for ds in ds_names:
        command += ['DEF:%s=%s:%s:AVERAGE' % (ds, rrd_path, ds), 'XPORT:%s:%s' % (ds, ds)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError('rrdtool xport failed: %s' % result.stderr.strip())
    return json.loads(result.stdout)


def buildChartData(chart, range_name, sensors, xp, now=None):
    meta = xp['meta']
    columns = list(zip(*xp['data'])) if xp['data'] else [() for _ in sensors]
    decimals = chart['decimals']
    series = []
    for sensor, column in zip(sensors, columns):
        series.append({
            'name': sensor['name'],
            'color': sensor.get('color'),
            'values': [None if v is None or v != v else round(v, decimals) for v in column],
        })
    return {
        'id': chart['id'],
        'range': range_name,
        'title': chart['title'],
        'label': chart['label'],
        'unit': chart['unit'],
        'decimals': decimals,
        'start': int(meta['start']),
        'step': int(meta['step']),
        'generated': int(now if now is not None else time.time()),
        'series': series,
    }


def linkedCharts():
    """Charts this site shows from another site's exported data instead of its own sensors:
    config['linked_charts'] = {chart id: that site's data/ URL}, e.g. camp and quest drawing red
    camp's lake chart, so only red camp reads the lake buoy. The page fetches them from there (that
    site must allow it: an Access-Control-Allow-Origin header)."""
    linked = {}
    known = [c['id'] for c in CHARTS]
    for chart_id, url in config.get('linked_charts', {}).items():
        if chart_id in known and isinstance(url, str) and url.startswith('https://'):
            linked[chart_id] = url if url.endswith('/') else url + '/'
    return linked


def exportData(ranges):
    """Export the given ranges for every enabled chart. Returns ({filename: dict}, errors)."""
    files = {}
    errors = []
    linked = linkedCharts()
    charts = [c for c in enabledCharts() if c['id'] not in linked]
    own = [c['id'] for c in charts]
    # Which charts this site has, in page order; site/index.html builds its cards from this.
    files['charts.json'] = {'charts': [c['id'] for c in CHARTS if c['id'] in own or c['id'] in linked]}
    if linked:
        files['charts.json']['sources'] = linked
    for chart in charts:
        sensors = chartSensors(chart)
        rrd_path = os.path.join(DIR, 'database', chart['rrd'])
        for range_name in ranges:
            try:
                xp = xport(rrd_path, [s['ds_name'] for s in sensors], RANGES[range_name])
                files['%s_%s.json' % (chart['id'], range_name)] = buildChartData(chart, range_name, sensors, xp)
            except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as e:
                errors.append('%s %s export failed: %s' % (chart['id'], range_name, e))
    return files, errors


def s3Prefix():
    """Folder in the bucket for this site, e.g. 'quest/' when several sites share a bucket."""
    prefix = config.get('s3_prefix', '').strip('/')
    return prefix + '/' if prefix else ''


def uploadData(files, s3_client, bucket):
    """Upload gzipped JSON with a short cache time, so CloudFront and browsers see new data."""
    errors = []
    for filename, payload in files.items():
        body = gzip.compress(json.dumps(payload, separators=(',', ':')).encode())
        try:
            s3_client.put_object(Bucket=bucket, Key='%sdata/%s' % (s3Prefix(), filename), Body=body,
                                 ContentType='application/json', ContentEncoding='gzip',
                                 CacheControl='max-age=60')
        except Exception as e:
            errors.append('upload of %s failed: %s' % (filename, e))
    return errors


if __name__ == '__main__':
    # Write the files locally for inspection: python3 export_data.py [day week month year]
    import sys
    files, errors = exportData(sys.argv[1:] or list(RANGES))
    out = os.path.join(DIR, 'latest_data')
    os.makedirs(out, exist_ok=True)
    for filename, payload in files.items():
        with open(os.path.join(out, filename), 'w') as f:
            json.dump(payload, f, separators=(',', ':'))
    print('\n'.join(errors) or 'wrote %d files to %s' % (len(files), out))
