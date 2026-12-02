#!/usr/bin/env python3

from html.parser import HTMLParser
from subprocess import getstatusoutput
import urllib.request
import urllib.error

from datetime import datetime
import temperature
import os
import math
import pprint
import time
import utils
from config import config

DIR = os.path.dirname(os.path.realpath(__file__))

class BuoyOfflineError(Exception):
    pass

def setBuoyOffline(offline=True):
    pp = pprint.PrettyPrinter(indent=4)
    config['lake_temp_buoy_offline'] = offline
    f = open(os.path.join(DIR, 'config.py'), 'w')
    f.write('config = %s' % pp.pformat(config))

BUOY_URL = "https://www.wqdatalive.com/project/applet/html/831"

class _TableRows(HTMLParser):
    """Collect the text of each cell, per <tr> without a class attribute (the data rows).

    Uses the standard library instead of BeautifulSoup, which takes ~6 s to import on a Pi 1.
    """
    def __init__(self):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self._row = [] if 'class' not in dict(attrs) else None
        elif tag == 'td' and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == 'td' and self._cell is not None:
            self._row.append(''.join(self._cell).strip())
            self._cell = None
        elif tag == 'tr' and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

def parseRows(page_html):
    """[(param, value, units), ...] from the buoy page's data rows."""
    parser = _TableRows()
    parser.feed(page_html)
    return [row[:3] for row in parser.rows if len(row) >= 3]

def fetchPage():
    # urllib instead of requests, which takes ~8 s to import on a Pi 1.
    with urllib.request.urlopen(BUOY_URL, timeout=10) as response:
        return response.read().decode(response.headers.get_content_charset() or 'utf-8')

def getReadings():
    try:
        page_html = fetchPage()
        readings = {}

        for param, value, units in parseRows(page_html):
            param = param.lower().replace(" ","_").replace(".","")
            value = float(value.lower().replace(" ","_"))
            units = units.lower().replace(" ","_")
            if param in readings:
                param += "_"+units
            if units == "c":
                if value == -100000.00:
                    setBuoyOffline(True)
                    raise BuoyOfflineError("Lake temp -100000.00c (error state), buoy set to offline")
                value = utils.convert_c_to_f(value)
                units = "f"
            value = math.floor(value*10)/10
            readings[param] = (value, units)

        return readings
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        setBuoyOffline(True)
        raise BuoyOfflineError("Lake temp connection timeout, buoy set to offline")

def populateInitialSensorData():
    conn = utils.dbConnection()
    cur = conn.cursor()
    readings = getReadings()
    for serial_code in readings:
        cur.execute('INSERT INTO sensors \
                        (serial_code, name) \
                     VALUES \
                        (?, ?)',
                        (serial_code, serial_code))
        conn.commit()

def writeReadingsToDb(readings):
    for serial_code in readings:
        temperature.addTemp(serial_code, readings[serial_code][0])

#This runs once per hour to check if an offline buoy is back
def checkBuoy():
    if not config.get('lake_temp_sensors_disabled', True):
        if config.get('lake_temp_buoy_offline', False):
            try:
                readings = getReadings()
                if readings:
                    setBuoyOffline(False)
                    utils.sendAlertEmail(["Buoy is back! Set to online"])
            except BuoyOfflineError:
                pass

def process():
    """Read the buoy and store it. Returns {param: (value, units)}, or None if it wasn't read."""
    readings = None
    lake_temp_sensors_disabled = config.get('lake_temp_sensors_disabled', True)
    lake_temp_buoy_offline = config.get('lake_temp_buoy_offline', False)
    if not lake_temp_sensors_disabled and not lake_temp_buoy_offline:
        errors = []
        try:
            tic = time.perf_counter()
            readings = getReadings()
            toc = time.perf_counter()
            print(f"getReadings took {toc - tic:0.4f} seconds")

            errors.extend(utils.writeReadingsToRrd('lake_temp.rrd', config['lake_temp_sensors'], readings))
            tic = time.perf_counter()
            writeReadingsToDb(readings)
            toc = time.perf_counter()
            print(f"writeReadingsToDb took {toc - tic:0.4f} seconds")

            errors.extend(utils.writeReadingsToRrd('wind_speed.rrd', config['wind_speed_sensors'], readings))
            
        except BuoyOfflineError as e:
            errors.append(str(e))
        if len(errors):
            if 'gmail' in config:
                utils.sendAlertEmail(errors)
            print('\n'.join(errors))
    return readings

def setCalmAlarmState(in_alarm=True):
    pp = pprint.PrettyPrinter(indent=4)
    config['lake_calm_in_alarm'] = in_alarm
    f = open(os.path.join(DIR, 'config.py'), 'w')
    f.write('config = %s' % pp.pformat(config))

def setGlassAlarmState(in_alarm=True):
    pp = pprint.PrettyPrinter(indent=4)
    config['lake_glass_in_alarm'] = in_alarm
    f = open(os.path.join(DIR, 'config.py'), 'w')
    f.write('config = %s' % pp.pformat(config))

def checkCalmness():
    calm_in_alarm = config.get('lake_calm_in_alarm', False)
    glass_in_alarm = config.get('lake_glass_in_alarm', False)
    now = datetime.now()
    if 21 <= now.hour or now.hour < 6:
        if calm_in_alarm or glass_in_alarm:
            pass
        else:
            return
    lake_temp_sensors_disabled = config.get('lake_temp_sensors_disabled', True)
    lake_temp_buoy_offline = config.get('lake_temp_buoy_offline', False)
    if not lake_temp_sensors_disabled and not lake_temp_buoy_offline:
        rrd_path = os.path.join(DIR, 'database/wind_speed.rrd')
        command = f"rrdtool graph test.png --start -1hour 'DEF:data={rrd_path}:lake_wind_speed:AVERAGE' PRINT:data:AVERAGE:%lf|awk 'NR>1'"
        status, output = getstatusoutput(command)

        if status == 0:
            wind_speed = float(output)
            # This is in meters per second
            wind_threshold = 1
            wind_threshold_glass = 0.5
            if wind_speed < wind_threshold_glass:
                if not glass_in_alarm:
                    utils.sendAlertEmail(["The lake is GLASS!", f"{wind_speed:.1f} m/s average over the past hour"])
                    setGlassAlarmState(True)
            elif wind_speed < wind_threshold:
                if glass_in_alarm and not calm_in_alarm:
                    utils.sendAlertEmail(["The lake isn't that glassy anymore, but still very calm!", f"{wind_speed:.1f} m/s average over the past hour"])
                    setGlassAlarmState(False)
                elif not calm_in_alarm:
                    utils.sendAlertEmail(["The lake is very calm!", f"{wind_speed:.1f} m/s average over the past hour"])
                    setCalmAlarmState(True)
            elif calm_in_alarm or glass_in_alarm:
                utils.sendAlertEmail(["The lake isn't that calm anymore.", f"{wind_speed:.1f} m/s average over the past hour"])
                setCalmAlarmState(False)
                setGlassAlarmState(False)
        else:
            utils.sendAlertEmail(["checkCalmness error!", f"{status} {output}"])

if __name__ == "__main__":
    process()

