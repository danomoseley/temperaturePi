#!/usr/bin/env python3
import os
import re
import time
from config import config
from subprocess import getstatusoutput
from utils import sendAlert, alertsConfigured, getExceptionInfo
try:   # only a site with a BMP280 pressure sensor needs these (requirements-optional.txt)
    import board
    import busio
    import adafruit_bmp280
except (ImportError, NotImplementedError):
    board = busio = adafruit_bmp280 = None
from utils import convert_c_to_f
import temperature

DIR = os.path.dirname(os.path.realpath(__file__))

def readPressureSensors():
    errors = []
    if adafruit_bmp280 is None:
        raise RuntimeError('pressure sensor support is not installed: pip install adafruit-circuitpython-bmp280')
    i2c = busio.I2C(board.SCL, board.SDA)
    sensor = adafruit_bmp280.Adafruit_BMP280_I2C(i2c)

    rrd_path = os.path.join(DIR, 'database', 'pressure.rrd')
    pressure_hpa = sensor.pressure
    pressure_inhg = pressure_hpa / 33.86389
    command = '/usr/bin/rrdtool update %s N:%s' % (rrd_path, pressure_inhg)
    status, message = getstatusoutput(command)
    if status != 0:
        errors.append('Error running %s - %d - %s' % (command, status, message))

    rrd_path = os.path.join(DIR, 'database', 'pressure_hpa.rrd')
    command = '/usr/bin/rrdtool update %s N:%s' % (rrd_path, pressure_hpa)
    status, message = getstatusoutput(command)
    if status != 0:
        errors.append('Error running %s - %d - %s' % (command, status, message))

    data = {"hpa":pressure_hpa,"inhg":pressure_inhg}

    # Also in sensor_values.db (inches, as the chart shows), so the database has every reading.
    for sensor in config.get('pressure_sensors', {}).values():
        try:
            temperature.addTemp('pressure-%s' % sensor['ds_name'], pressure_inhg, name=sensor['name'])
        except Exception as e:
            errors.append('Saving pressure to the database failed: %s' % e)
        break   # one BMP280

    #print("\nTemperature: %0.1f F" % convert_c_to_f(sensor.temperature))
    #print("Pressure: %0.1f hPa" % pressure_hpa)
    #print("Pressure: %0.1f In" % pressure_inhg)
    #print("Altitude: %0.2f feet" % (sensor.altitude * 3.2808))

    return (data, errors)

def process():
    errors = []
    data = {}
    try:
        data, sensor_errors = readPressureSensors()
        errors.extend(sensor_errors)
    except Exception as e:
        errors.append(getExceptionInfo(e))

    if len(errors):
        if alertsConfigured():
            sendAlert(errors)
        print('\n'.join(errors))

    return data

if __name__ == "__main__":
    process()
