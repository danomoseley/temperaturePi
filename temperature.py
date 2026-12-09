#!/usr/bin/env python3

import os
import sys
import glob
import traceback
import re
import smtplib
import sqlite3
import subprocess
import threading
import time
from config import config
from subprocess import getstatusoutput
from utils import processAlerts, alertsConfigured, getActiveAlertKeys, getExceptionInfo
from utils import dbConnection, dbWrite, migrate
from thermostat import runThermostat

# Where the kernel exposes 1-wire probes. Tests point this at a temp directory of fake probes.
W1_DEVICES_DIR = '/sys/bus/w1/devices'

# Held while reading probes, so the daemon's 10-second reads and the 5-minute job don't interleave
# (a bulk conversion touches every probe on the bus).
W1_LOCK = threading.Lock()

def loadW1Modules():
    modules = open('/proc/modules').read()
    if 'w1_therm' not in modules:
        getstatusoutput('sudo modprobe w1-therm')
    if 'w1_gpio' not in modules:
        getstatusoutput('sudo modprobe w1-gpio')

def provisionDatabase():
    DIR = os.path.dirname(os.path.realpath(__file__))
    schema_filepath = os.path.join(DIR, 'sensor_values_schema.sql')
    with open(schema_filepath, 'rt') as f:
        schema = f.read()
        conn = dbConnection()
        conn.executescript(schema)
    migrate(conn)
    populateInitialSensorData()

def populateInitialSensorData():
    for serial_code in config['temp_sensors']:
        sensor = config['temp_sensors'][serial_code]
        name = sensor['name']
        with dbWrite() as cur:
            cur.execute('INSERT INTO sensors \
                            (serial_code, name) \
                         VALUES \
                            (?, ?)',
                            (serial_code, name))

def getSensorSerialCodeMap():
    sensors = {}
    conn = dbConnection()
    cur = conn.cursor()
    cur.execute('SELECT \
                     id, serial_code, name \
                 FROM sensors WHERE deleted = 0;')
    for row in cur.fetchall():
        sensors[row[1]] = {
                'id': row[0],
                'serial_code': row[1],
                'name': row[2]
            }
    return sensors

def getSensorBySerialCode(serial_code):
    conn = dbConnection()
    cur = conn.cursor()
    cur.execute('SELECT \
                     id, serial_code, name \
                 FROM sensors WHERE deleted = 0 and serial_code = ?;',
                 (serial_code,))
    row = cur.fetchone()
    if row is None:
        return None
    return {
        'id': row[0],
        'serial_code': row[1],
        'name': row[2]
    }

def addTemp(serial_code, value, name=None):
    """Store one reading. Any sensor kind (humidity, pressure, ...) uses this too, passing name for
    a sensor that isn't in temp_sensors."""
    sensor = getSensorBySerialCode(serial_code)
    if sensor is None:
        # A sensor that was added to config.py after the database was created.
        with dbWrite() as cur:
            cur.execute('INSERT INTO sensors (serial_code, name) VALUES (?, ?)',
                            (serial_code, name or config['temp_sensors'][serial_code]['name']))
        sensor = getSensorBySerialCode(serial_code)
    with dbWrite() as cur:
        cur.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (?, ?)',
                        (sensor['id'], value))

    if sensor['id'] == 2 and config.get("daily_basement_heat_cost", False):
        logDailyHeatingMinutes(sensor['id'], value)

def getLastTemp(sensor_id):
    conn = dbConnection()
    cur = conn.cursor()
    cur.execute('SELECT value FROM sensor_readings WHERE sensor_id = ? ORDER BY timestamp DESC LIMIT 1 OFFSET 1;',
                    (sensor_id,))
    row = cur.fetchone()
    return row[0]

def logDailyHeatingMinutes(sensor_id, temp):
    last_temp = getLastTemp(sensor_id)
    if temp > last_temp:
        incrementDailyHeatingMinutes(sensor_id)

def getCurrentDailyHeatingMinutes(sensor_id):
    conn = dbConnection()
    cur = conn.cursor()
    cur.execute('SELECT heat_minutes FROM daily_heating_minutes WHERE sensor_id = ? and heat_date = date("now","localtime");',
                    (sensor_id,))
    row = cur.fetchone()
    if row:
        return row[0]
    else:
        return None

def incrementDailyHeatingMinutes(sensor_id):
    current_daily_heating_minutes = getCurrentDailyHeatingMinutes(sensor_id)
    with dbWrite() as cur:
        if current_daily_heating_minutes:
            cur.execute('UPDATE daily_heating_minutes set heat_minutes=? WHERE heat_date=date("now","localtime") and sensor_id=?;',
                        (current_daily_heating_minutes+5, sensor_id,))
        else:
            cur.execute('INSERT INTO daily_heating_minutes (heat_date, sensor_id, heat_minutes) VALUES (date("now","localtime"), ?, 5)',
                        (sensor_id,))

def _writeTrigger(trigger):
    """Write the bulk-conversion trigger. Directly if allowed (the daemon's systemd unit grants the
    pi user write access, since sudo every 10 s would flood the auth log), else via sudo."""
    # The newline matters: without it the kernel ignores the write but still reports success.
    try:
        with open(trigger, 'w') as f:
            f.write('trigger\n')
        return True
    except PermissionError:
        pass
    result = subprocess.run(['sudo', '-n', 'tee', trigger], input='trigger\n', capture_output=True,
                            text=True, timeout=10)
    return result.returncode == 0

def bulkConvert():
    """Start a temperature conversion on every probe at once (~0.75 s total instead of 0.75 s per
    probe). Returns True when the values are ready. Call with W1_LOCK held."""
    trigger = os.path.join(W1_DEVICES_DIR, 'w1_bus_master1', 'therm_bulk_read')
    if not os.path.exists(trigger):
        return False
    try:
        if not _writeTrigger(trigger):
            return False
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with open(trigger) as f:
                state = f.read().strip()
            if state == '1':      # conversion done, values ready
                return True
            if state != '-1':     # 0 = no bulk conversion happened
                return False
            time.sleep(0.05)      # -1 = still converting
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False

def readW1Temperature(device_dir):
    """After bulkConvert: the kernel's already CRC-checked value. Returns (temp_f, None) or (None, reason)."""
    with open(os.path.join(device_dir, 'temperature')) as f:
        raw = int(f.read().strip())
    if raw == 85000:
        return None, 'power-on reset value (85.0 C)'
    return (raw / 1000) * 9 / 5 + 32, None

def readW1Sensor(data_file_path):
    """Read one DS18B20. Returns (temp_f, None) or (None, reason)."""
    with open(data_file_path, 'r') as f:
        line_1 = f.readline().rstrip()
        line_2 = f.readline().rstrip()
    if not line_1.endswith('YES'):
        return None, 'CRC check failed (%s)' % (line_1.split()[-1] if line_1 else 'empty read')
    temp_re = re.search(r"t=(-?\d+)$", line_2)
    if not temp_re:
        return None, 'no temperature in %r' % line_2
    raw = int(temp_re.group(1))
    if raw == 85000:
        # 85.000 C is the chip's power-on value: it lost power or hasn't converted yet.
        return None, 'power-on reset value (85.0 C)'
    return (raw / 1000) * 9 / 5 + 32, None

def readSensors():
    """Returns (data, alerts). alerts is {key: message} for every problem that is true right now;
    utils.processAlerts emails each one once, and again when it recovers."""
    alerts = {}
    data = {}
    thermostat_data = []
    active_alerts = getActiveAlertKeys()
    hysteresis = config.get('alert_hysteresis', 1.0)

    rrd_orders = [c['rrd_order'] for c in config['temp_sensors'].values() if 'rrd_order' in c]
    temps = ['NaN'] * (max(rrd_orders) if rrd_orders else 0)

    loadW1Modules()
    with W1_LOCK:
        bulk = bulkConvert()

        present = set()
        for file_path in sorted(glob.glob(os.path.join(W1_DEVICES_DIR, '28-*'))):
            sensor_id = os.path.basename(file_path)
            present.add(sensor_id)
            if sensor_id not in config['temp_sensors']:
                print("%s not found in config, skipping" % sensor_id)
                continue
            sensor_config = config['temp_sensors'][sensor_id]
            # Per-sensor limits, e.g. 'max_f': 250 for a stove probe. Defaults match the old fixed range.
            min_f = sensor_config.get('min_f', -100)
            max_f = sensor_config.get('max_f', 120)

            temp_f = None
            reason = None
            for attempt in range(5):
                if attempt:
                    time.sleep(2)
                try:
                    if bulk and attempt == 0:
                        temp_f, reason = readW1Temperature(file_path)
                    else:
                        temp_f, reason = readW1Sensor(file_path + '/w1_slave')
                except (OSError, ValueError) as e:
                    temp_f, reason = None, str(e)
                if temp_f is not None and not (min_f < temp_f < max_f):
                    reason = 'reading %.1f outside %s to %s' % (temp_f, min_f, max_f)
                    temp_f = None
                if temp_f is not None:
                    break

            # One bad read that a retry fixes is normal on a long 1-wire bus; only alert if all 5 fail.
            if temp_f is None:
                alerts['read_failed:%s' % sensor_id] = '%s sensor %s: 5 failed reads, last: %s' % (
                    sensor_config['name'], sensor_id, reason)
                continue

            addTemp(sensor_id, temp_f)
            data[sensor_config['ds_name']] = temp_f
            if sensor_config.get("thermostat_enabled", False):
                thermostat_data.append({'sensor_config':sensor_config, 'current_temp_f':temp_f})
            if 'rrd_order' in sensor_config:
                temps[sensor_config['rrd_order']-1] = temp_f

            threshold = sensor_config.get('alert_threshold')
            if threshold:
                threshold = float(threshold)
                key = 'below_threshold:%s' % sensor_id
                # Once alerting, stay in alert until it's back above threshold + hysteresis,
                # so a reading hovering at the threshold doesn't send alert/recovered pairs all night.
                limit = threshold + hysteresis if key in active_alerts else threshold
                if temp_f < limit:
                    if temp_f < threshold:
                        alerts[key] = "%s current temp %.1f is below threshold of %s" % (sensor_config['name'], temp_f, threshold)
                    else:
                        alerts[key] = "%s current temp %.1f, back above %s but not yet %s" % (sensor_config['name'], temp_f, threshold, threshold + hysteresis)

    for x, missing_sensor_config in config['temp_sensors'].items():
        if x not in present and not missing_sensor_config.get('disabled', False):
            alerts['missing:%s' % x] = '%s sensor missing (%s)' % (missing_sensor_config['name'], x)

    if temps:
        DIR = os.path.dirname(os.path.realpath(__file__))
        rrd_path = os.path.join(DIR, 'database', 'temp.rrd')
        temp_values = ':'.join(map(str, temps))
        command = '/usr/bin/rrdtool update %s N:%s' % (rrd_path, temp_values)
        status, message = getstatusoutput(command)
        if status != 0:
            alerts['rrd_update'] = 'Error running %s - %d - %s' % (command, status, message)

    if thermostat_data:
        thermostat_errors = runThermostat(thermostat_data)
        if thermostat_errors:
            alerts['thermostat'] = '\n'.join(thermostat_errors)

    return (data, alerts)

def getDailySensorReadingMetrics():
    conn = dbConnection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM daily_sensor_metrics ORDER BY current desc;")
    colwidth = 15
    print('Name'.ljust(colwidth) \
            +'Current'.ljust(colwidth) \
            +'Average'.ljust(colwidth) \
            +'Min'.ljust(colwidth) \
            +'Max'.ljust(colwidth))
    for row in cur.fetchall():
        print(row[0].ljust(colwidth) \
                + str(row[1]).ljust(colwidth) \
                + str(row[2]).ljust(colwidth) \
                + str(row[3]).ljust(colwidth) \
                + str(row[4]).ljust(colwidth))

def process():
    DIR = os.path.dirname(os.path.realpath(__file__))
    db_filename = 'sensor_values.db'
    db_filepath = os.path.join(DIR, 'database', db_filename)
    db_is_new = not os.path.exists(db_filepath)

    if db_is_new:
        provisionDatabase()

    alerts = {}
    data = {}
    partial = False
    try:
        data, alerts = readSensors()
    except Exception as e:
        alerts['exception:temperature'] = getExceptionInfo(e)
        partial = True

    for message in alerts.values():
        print(message)
    if alertsConfigured():
        processAlerts(alerts, partial=partial)

    #getDailySensorReadingMetrics()
    return data

if __name__ == '__main__':
    process()

