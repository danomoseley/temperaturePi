#!/usr/bin/python3
import json
import os
import subprocess
from subprocess import getstatusoutput
from config import config
from datetime import datetime, timedelta
import time
import temperature
import lake_temp
import pressure
import humidity
import radon
import graphs
import export_data
import utils
try:   # Pillow draws the PNGs; without it (not installed yet) graphs.py draws them with rrdtool
    import pngchart
except ImportError:
    pngchart = None

import boto3

def roundDownDatetime(dt):
    delta_min = dt.minute % 5
    return datetime(dt.year, dt.month, dt.day,
                             dt.hour, dt.minute - delta_min)

# Hour of the day (local time) for the once-a-day yearly graphs.
YEARLY_GRAPH_HOUR = 3

def graphSchedule(start_time):
    """Which slow-changing graph sets to redraw on the run starting at start_time.

    Weekly and monthly points are 1-hour averages, so redraw them hourly; yearly points are
    1-day averages, so once a day. Each set gets its own 5-minute slot so no run draws two.
    Returns (weekly, monthly, yearly).
    """
    minute = start_time.minute
    weekly = minute < 5
    monthly = 5 <= minute < 10
    yearly = start_time.hour == YEARLY_GRAPH_HOUR and 10 <= minute < 15
    return weekly, monthly, yearly

def footerExtra():
    """Notes after the time on the daily temperature PNG, as graphs.py added them."""
    extra = ''
    if utils.getState("thermostat_away", False):
        extra += ' | AWAY'
    if utils.getState("thermostat_out", False):
        extra += ' | OUT'
    if config.get("daily_basement_heat_cost", False):
        minutes = temperature.getCurrentDailyHeatingMinutes(2)
        extra += ' | $%.2f basement heat' % round((minutes / 60) * 4 * .17758, 2)
    return extra

def drawPngGraphs(directory, data_files, only):
    """Draw PNGs with Pillow from this run's exported chart data: each wanted file whose chart and
    range were exported on this run (daily every run; weekly/monthly/yearly on their schedule).
    only=None means every chart in every exported range. Returns (drawn filenames, errors)."""
    os.makedirs(directory, exist_ok=True)
    wanted = []
    if only is None:
        for name, chart in data_files.items():
            if name != 'charts.json':
                part = {v: k for k, v in pngchart.RANGE_FILES.items()}[chart['range']]
                wanted += ['%s_%s.png' % (chart['id'], part), '%s_%s_mobile.png' % (chart['id'], part)]
    else:
        wanted = sorted(only)
    drawn, errors = [], []
    for filename in wanted:
        parsed = pngchart.parseFilename(filename)
        if parsed is None:
            errors.append('png_graphs: %s is not a graph filename' % filename)
            continue
        chart_id, range_name, mobile = parsed
        chart = data_files.get('%s_%s.json' % (chart_id, range_name))
        if chart is None:
            continue    # that range isn't exported on this run, or the site has no such chart
        title = pngchart.graphTitle(chart_id, chart['title'], range_name, config.get('site_display_name'))
        extra = footerExtra() if (chart_id, range_name) == ('temp', 'day') else ''
        try:
            pngchart.render(chart, os.path.join(directory, filename), mobile=mobile, title=title,
                            footer_extra=extra)
            drawn.append(filename)
        except Exception as e:
            errors.append('%s: %s' % (filename, utils.getExceptionInfo(e)))
    return drawn, errors

def uploadDrawnPngs(s3, directory, s3_bucket, filenames):
    expires = roundDownDatetime(datetime.utcnow() + timedelta(minutes=5))
    expires_1_hour = roundDownDatetime(datetime.utcnow() + timedelta(hours=1))
    expires_15_minutes = roundDownDatetime(datetime.utcnow() + timedelta(minutes=15))
    for file in filenames:
        if 'radon' in file:
            upload_expires = expires_1_hour
        elif 'daily' in file:
            upload_expires = expires
        else:
            upload_expires = expires_15_minutes
        s3.upload_file(os.path.join(directory, file), s3_bucket, f"{export_data.s3Prefix()}latest_graphs/{file}",
                       ExtraArgs={'Expires': upload_expires, 'ContentType': 'image/png'})

def uploadPngGraphs(s3, DIR, s3_bucket, start_time, process_radon_sensors, create_weekly,
                    create_monthly, create_yearly, create_radon_extras, only):
    """The rrdtool way (graphs.py), used when Pillow isn't installed."""
    graphs.createGraphs(daily=True, radon=process_radon_sensors, only=only)

    expires = roundDownDatetime(datetime.utcnow() + timedelta(minutes=5))
    expires_1_hour = roundDownDatetime(datetime.utcnow() + timedelta(hours=1))
    expires_15_minutes = roundDownDatetime(datetime.utcnow() + timedelta(minutes=15))

    directory = os.path.join(DIR, 'latest_graphs')

    tic = time.perf_counter()
    for file in os.listdir(directory):
        if only is not None and file not in only:
            continue    # left over from when more PNGs were drawn; uploading it would show a frozen chart
        upload_expires = expires_1_hour if 'radon' in file else expires
        s3.upload_file(os.path.join(directory, file), s3_bucket, f"{export_data.s3Prefix()}latest_graphs/{file}",
                                         ExtraArgs={'Expires': upload_expires, 'ContentType': 'image/png'})
    toc = time.perf_counter()
    print(f"Daily graphs upload took {toc - tic:0.4f} seconds")

    if create_weekly or create_monthly or create_yearly:
        graphs.createGraphs(daily=False, weekly=create_weekly, monthly=create_monthly, yearly=create_yearly,
                            radon=create_radon_extras, only=only)

        tic = time.perf_counter()
        for file in os.listdir(directory):
            upload_expires = expires_1_hour if 'radon' in file else expires_15_minutes
            s3.upload_file(os.path.join(directory, file), s3_bucket, f"{export_data.s3Prefix()}latest_graphs/{file}",
                                             ExtraArgs={'Expires': upload_expires, 'ContentType': 'image/png'})
        toc = time.perf_counter()
        print(f"Extra graph uploads took {toc - tic:0.4f} seconds")

def siteSlug():
    return config['site_display_name'].lower().replace(' ', '_')

def process(create_weekly=None, create_monthly=None, create_yearly=None, process_radon_sensors=None,
            create_radon_extras=None, s3=None, publish=None):
    """One 5-minute run. The daemon passes its long-lived S3 client and MQTT publish(topic, payload)
    function; run standalone, this creates a client and publishes with mosquitto_pub."""
    DIR = os.path.dirname(os.path.realpath(__file__))
    overall_tic = time.perf_counter()

    start_time = datetime.now()

    data = {}
    errors = []

    if config.get('radon_sensors_disabled', False):
        # Radon monitors read elsewhere (e.g. by Home Assistant): skip reading and graphing them.
        process_radon_sensors = create_radon_extras = False
    if process_radon_sensors is None:
        process_radon_sensors = start_time.minute < 5

    if os.path.isfile(os.path.join(DIR, 'database', 'temp.rrd')):
        tic = time.perf_counter()
        data["temperature"] = temperature.process()
        toc = time.perf_counter()
        print(f"Temperature processing took {toc - tic:0.4f} seconds")

    if os.path.isfile(os.path.join(DIR, 'database', 'humidity.rrd')):
        tic = time.perf_counter()
        data["humidity"] = humidity.process()
        toc = time.perf_counter()
        print(f"Humidity processing took {toc - tic:0.4f} seconds")

    if os.path.isfile(os.path.join(DIR, 'database', 'pressure.rrd')):
        tic = time.perf_counter()
        data["pressure"] = pressure.process()
        toc = time.perf_counter()
        print(f"Pressure processing took {toc - tic:0.4f} seconds")

    if os.path.isfile(os.path.join(DIR, 'database', 'radon.rrd')):
        if process_radon_sensors:
            tic = time.perf_counter()
            radon.process()
            toc = time.perf_counter()
            print(f"Radon processing took {toc - tic:0.4f} seconds")
        else:
            print("Skipping radon processing")

    if os.path.isfile(os.path.join(DIR, 'database', 'lake_temp.rrd')):
        tic = time.perf_counter()
        data["lake"] = lake_temp.process()
        toc = time.perf_counter()
        print(f"Lake Temp processing took {toc - tic:0.4f} seconds")

    if 'mqtt' in config and 'host' in config['mqtt']:
        topic = 'temperaturePi/%s/sensors' % siteSlug()
        # A failed publish (broker down) is printed and the run carries on to the graphs and upload.
        try:
            payload = json.dumps(data)
            if publish is not None:
                if not publish(topic, payload):
                    errors.append('MQTT publish failed - not connected to %s' % config['mqtt']['host'])
            else:
                # Argument list, not a shell string, so quotes in the JSON can't break the command.
                command = ['/usr/bin/mosquitto_pub', '-t', topic, '-h', config['mqtt']['host'], '-m', payload]
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                if result.returncode != 0:
                    errors.append('MQTT publish failed - %d - %s' % (result.returncode, result.stderr.strip()))
        except (OSError, subprocess.TimeoutExpired, TypeError, ValueError) as e:
            errors.append('MQTT publish failed - %s' % e)

    # Which slow-changing ranges to refresh on this run, for both the data and the PNGs.
    if create_radon_extras is None:
        create_radon_extras = start_time.minute < 15
    weekly, monthly, yearly = graphSchedule(start_time)
    if create_weekly is None:
        create_weekly = weekly
    if create_monthly is None:
        create_monthly = monthly
    if create_yearly is None:
        create_yearly = yearly

    s3_bucket = config['s3_bucket']

    # Chart data for the browser-drawn page (site/index.html). Cheap, so it goes first.
    tic = time.perf_counter()
    ranges = ['day'] + [name for name, wanted in
                        (('week', create_weekly), ('month', create_monthly), ('year', create_yearly)) if wanted]
    data_files, export_errors = export_data.exportData(ranges)
    errors.extend(export_errors)
    # One S3 client for everything: creating one takes several seconds on a Pi 1.
    if s3 is None:
        s3 = boto3.client('s3')
    errors.extend(export_data.uploadData(data_files, s3, s3_bucket))
    toc = time.perf_counter()
    print(f"Data export and upload ({', '.join(ranges)}) took {toc - tic:0.4f} seconds")

    # PNG graphs: True = all (default), False = none, or a list of filenames to keep drawing,
    # e.g. ['temp_daily.png'] for a phone widget.
    png_graphs = config.get('png_graphs', True)
    if png_graphs and pngchart is not None:
        only = None if png_graphs is True else set(png_graphs)
        tic = time.perf_counter()
        directory = os.path.join(DIR, 'latest_graphs')
        drawn, png_errors = drawPngGraphs(directory, data_files, only)
        errors.extend(png_errors)
        try:
            uploadDrawnPngs(s3, directory, s3_bucket, drawn)
        except Exception as e:
            errors.append('PNG upload failed: %s' % e)
        toc = time.perf_counter()
        print(f"PNG graphs ({len(drawn)}) drawn and uploaded in {toc - tic:0.4f} seconds")
    elif png_graphs:
        only = None if png_graphs is True else set(png_graphs)
        uploadPngGraphs(s3, DIR, s3_bucket, start_time, process_radon_sensors, create_weekly,
                        create_monthly, create_yearly, create_radon_extras, only)

    if os.path.isfile(os.path.join(DIR, 'database', 'lake_temp.rrd')):
        tic = time.perf_counter()
        lake_temp.checkCalmness()
        toc = time.perf_counter()
        print(f"Check lake calmness took {toc - tic:0.4f} seconds")

    for error in errors:
        print(error)

    overall_toc = time.perf_counter()
    print(f"Total processing took {overall_toc - overall_tic:0.4f} seconds")

if __name__ == '__main__':
    process()

