#!/usr/bin/env python3
import os
import re
import statistics
import time
from config import config
from subprocess import getstatusoutput
from utils import sendAlert, alertsConfigured, getExceptionInfo
import temperature

DIR = os.path.dirname(os.path.realpath(__file__))

HUMIDITY_READINGS = 3
# A DHT22 misses a read now and then (Red Camp: ~9 runs a day, almost always one at a time, and the
# next run fills the chart gap). Alert only after this many failed runs in a row (15 minutes), then
# every alert_repeat_hours while it lasts, and once when it reads again.
ALERT_AFTER_FAILED_RUNS = 3

failed_runs = 0          # consecutive failed runs (the daemon calls process() every 5 minutes)
alert_sent_at = None     # when the current outage was last alerted; None = no alert out

def readHumiditySensors():
    errors = []

    status, processes = getstatusoutput('ps aux')
    if not re.search("pigpiod", processes):
        getstatusoutput('sudo pigpiod -l -s 10')

    sensor_readings = [None]*(len(config['humidity_sensors'])+1)
    data = {}
    for gpio_pin, sensor in config['humidity_sensors'].items():
        failed_attempts = 0;
        readings = []
        while failed_attempts < 5:
            path = os.path.join(DIR, 'DHTXXD')
            status, output = getstatusoutput(path + ' -g' + str(gpio_pin))
            if re.match('0', output):
                humidity_re = re.search(r'(\d+\.\d+)$', output)
                humidity = humidity_re.group(1)
                readings.append(float(humidity))
                if len(readings) < HUMIDITY_READINGS:
                    time.sleep(2)  # the DHT22 needs 2 s between readings
                else:
                    # Median, not mean: a single bad reading is thrown out instead of averaged in.
                    humidity = statistics.median(readings)
                    sensor_readings[sensor['rrd_order']] = humidity
                    data[sensor['ds_name']] = humidity
                    try:   # also in sensor_values.db, so the database has every reading (Dec 2026)
                        temperature.addTemp('humidity-%s' % sensor['ds_name'], humidity,
                                            name='%s Humidity' % sensor['name'])
                    except Exception as e:
                        errors.append('Saving humidity to the database failed: %s' % e)
                    break
            else:
                failed_attempts += 1
        if failed_attempts == 5:
            errors.append('%d failed attempts at reading humidity on pin %d' % (failed_attempts, gpio_pin))

    sensor_readings = [x for x in sensor_readings if x is not None]
    if len(sensor_readings) == len(config['humidity_sensors']):
        rrd_path = os.path.join(DIR, 'database', 'humidity.rrd')
        humidity_values = ':'.join(map(str, sensor_readings))
        command = '/usr/bin/rrdtool update %s N:%s' % (rrd_path, humidity_values)
        status, message = getstatusoutput(command)
        if status != 0:
            errors.append('Error running %s - %d - %s' % (command, status, message))
    else:
        errors.append('Error processing humidity sensors')
    return (data, errors)

def process():
    errors = []
    data = {}
    try:
        data, sensor_errors = readHumiditySensors()
        errors.extend(sensor_errors)
    except Exception as e:
        errors.append(getExceptionInfo(e))

    if errors:
        print('\n'.join(errors))
    updateAlert(errors)
    return data

def updateAlert(errors):
    """Alert after ALERT_AFTER_FAILED_RUNS failed runs in a row; a failed send is retried next run."""
    global failed_runs, alert_sent_at
    if not errors:
        if alert_sent_at is not None and (not alertsConfigured() or
                sendAlert(['Humidity sensors reading again'], priority='default')):
            alert_sent_at = None
        failed_runs = 0
        return
    failed_runs += 1
    if failed_runs < ALERT_AFTER_FAILED_RUNS or not alertsConfigured():
        return
    repeat_seconds = config.get('alert_repeat_hours', 4) * 3600
    if alert_sent_at is None or time.time() - alert_sent_at >= repeat_seconds:
        lines = ['Humidity failing for %d runs in a row' % failed_runs] + errors
        if sendAlert(lines):
            alert_sent_at = time.time()

if __name__ == "__main__":
    process()
