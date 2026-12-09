#!/usr/bin/env python3
"""temperaturePi as one long-running service (systemd/temperaturePi.service).

Replaces the 5-minute cron job (upload_graphs.py) and the separate 10-second reader script:
  - fast thread: every few seconds, read the probes listed in config['high_resolution'] and publish
    them to temperaturePi/<site>/sensors_high_resolution when they change (and at least every
    heartbeat_seconds, so Home Assistant's expire_after doesn't trip).
  - slow thread: at every 5-minute mark, the same run upload_graphs.py does (sensors -> DB/RRD/alerts,
    MQTT, chart data, PNGs), with the modules loaded and the S3 client created once; hourly, the
    offline-buoy check that check_buoy_status.py did from cron.
  - backup thread (when config['remote'] is set): hourly incremental backup and weekly snapshot of
    database/ to the server (backup_db.py; was the hourly backup_db.py cron job).
The threads share temperature.W1_LOCK so their 1-wire reads don't interleave.

config['high_resolution'] (optional; without it only the slow thread runs):
    'interval_seconds': 10, 'heartbeat_seconds': 300,
    'sensors': [{'serial': '28-...', 'key': 'basement_heater'},
                {'serial': '28-...', 'key': 'woodstove', 'null_on_error': True}]
    A failed read leaves the key out of the message, or sends null with null_on_error.
"""
import json
import os
import signal
import threading
import time
import traceback
from datetime import datetime

from config import config
import backup_db
import lake_temp
import temperature
import upload_graphs
import utils

SLOW_PERIOD = 300   # seconds; runs land on :00, :05, ... like the old cron job
# A restart just before a 5-minute mark (red camp's daemon takes ~25 s to start) used to skip that
# run, and the RRDs then wrote a scaled-down point and a blank. Starting up to this long after a mark
# whose run hasn't happened, the daemon runs it straight away.
CATCH_UP_SECONDS = 150


def log(message):
    print(message, flush=True)


def nextBoundary(now, period=SLOW_PERIOD):
    """The next multiple of period (epoch seconds) after now."""
    return (int(now) // period + 1) * period


def currentSlot(now, period=SLOW_PERIOD):
    """The 5-minute mark (epoch seconds) now falls in."""
    return int(now) // period * period


def missedSlot(now, last_run_slot):
    """The slot to run right away at startup, or None: the current one, if it began less than
    CATCH_UP_SECONDS ago and no run has been recorded for it (e.g. by the process just stopped)."""
    slot = currentSlot(now)
    if now - slot < CATCH_UP_SECONDS and last_run_slot != slot:
        return slot
    return None


class HighResolution:
    """The 10-second probe message (what read_higher_res_sensors.sh used to do)."""

    def __init__(self, settings, publish, topic):
        self.sensors = settings['sensors']
        self.interval = settings.get('interval_seconds', 10)
        self.heartbeat = settings.get('heartbeat_seconds', 300)
        self.publish = publish
        self.topic = topic
        self.last_message = None
        self.last_published = 0

    def read(self):
        """{serial: temp_f or None}, one attempt per probe (the next try is seconds away)."""
        readings = {}
        with temperature.W1_LOCK:
            bulk = temperature.bulkConvert()
            for sensor in self.sensors:
                device = os.path.join(temperature.W1_DEVICES_DIR, sensor['serial'])
                try:
                    if bulk:
                        temp_f, _ = temperature.readW1Temperature(device)
                    else:
                        temp_f, _ = temperature.readW1Sensor(os.path.join(device, 'w1_slave'))
                except (OSError, ValueError):
                    temp_f = None
                readings[sensor['serial']] = temp_f
        return readings

    def message(self, readings):
        parts = {}
        for sensor in self.sensors:
            temp_f = readings.get(sensor['serial'])
            if temp_f is not None:
                parts[sensor['key']] = round(temp_f, 1)
            elif sensor.get('null_on_error'):
                parts[sensor['key']] = None
        return json.dumps(parts, separators=(',', ':'))

    def step(self, now):
        """Read and publish if changed or due. Returns True if a message went out."""
        message = self.message(self.read())
        if message == self.last_message and now - self.last_published < self.heartbeat:
            return False
        if self.publish(self.topic, message):
            self.last_message = message
            self.last_published = now
            return True
        return False


def runSlowJob(s3, publish, now=None):
    """One 5-minute run; an exception is logged and the service carries on. The :00 run also checks
    whether an offline lake buoy is back (was the hourly check_buoy_status.py cron job)."""
    started = now or datetime.now()
    try:
        upload_graphs.process(s3=s3, publish=publish)
    except Exception:
        log('5-minute run failed:\n' + traceback.format_exc())
    if started.minute < 5:
        try:
            lake_temp.checkBuoy()
        except Exception:
            log('buoy check failed:\n' + traceback.format_exc())


def fastLoop(high_res, stop):
    while not stop.is_set():
        started = time.monotonic()
        try:
            high_res.step(time.time())
        except Exception:
            log('high-resolution read failed:\n' + traceback.format_exc())
        stop.wait(max(0.5, high_res.interval - (time.monotonic() - started)))


def runSlot(s3, publish, slot):
    """Record the slot as run (so a restart doesn't run it again), then run it."""
    try:
        utils.setState('last_slow_run_slot', slot)
    except OSError as e:
        log('could not record the run: %s' % e)
    runSlowJob(s3, publish, now=datetime.fromtimestamp(slot + 1))


def slowLoop(s3, publish, stop):
    slot = missedSlot(time.time(), utils.getState('last_slow_run_slot', None))
    if slot is not None:
        log('running the %s run now (started just after it was due)'
            % datetime.fromtimestamp(slot).strftime('%H:%M'))
        runSlot(s3, publish, slot)
    while not stop.wait(max(0, nextBoundary(time.time()) - time.time() + 1)):
        runSlot(s3, publish, currentSlot(time.time()))


def secondsUntilMinute(now, minute):
    """Seconds from now (a datetime) to the next HH:minute:00."""
    seconds = ((minute - now.minute) % 60) * 60 - now.second - now.microsecond / 1e6
    return seconds if seconds > 0 else seconds + 3600


def backupLoop(job, stop):
    minute = backup_db.settings()['minute']
    while not stop.wait(secondsUntilMinute(datetime.now(), minute)):
        job.run(datetime.now())


def checkConfig():
    """Log config.py problems at start, and send the errors once as an alert (check_config.py)."""
    import check_config
    import utils
    errors, warnings = check_config.check(config)
    if errors or warnings:
        log(check_config.report(errors, warnings))
    if errors and utils.alertsConfigured():
        try:
            utils.sendAlert(['config.py problems on %s' % config.get('site_display_name', 'temperaturePi')] + errors)
        except Exception:
            log('could not send the config problems:\n' + traceback.format_exc())


def main():
    checkConfig()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    mqtt = None
    publish = None
    if 'mqtt' in config and 'host' in config['mqtt']:
        from mqtt_client import MqttConnection
        mqtt = MqttConnection(config['mqtt']['host'], upload_graphs.siteSlug())
        publish = mqtt.publish

    import boto3
    s3 = boto3.client('s3')

    threads = [threading.Thread(target=slowLoop, args=(s3, publish, stop), name='slow', daemon=True)]
    settings = config.get('high_resolution')
    if settings and publish:
        topic = 'temperaturePi/%s/sensors_high_resolution' % upload_graphs.siteSlug()
        threads.append(threading.Thread(target=fastLoop, args=(HighResolution(settings, publish, topic), stop),
                                        name='fast', daemon=True))
    remote = backup_db.remoteFromConfig()
    if remote:
        threads.append(threading.Thread(target=backupLoop, args=(backup_db.BackupJob(remote, log), stop),
                                        name='backup', daemon=True))
    for t in threads:
        t.start()
    log('temperaturePi daemon running: %s' % ', '.join(t.name for t in threads))

    stop.wait()
    log('stopping')
    deadline = time.monotonic() + 120   # let a 5-minute run in progress finish its writes; systemd
    for t in threads:                    # stops waiting at TimeoutStopSec=150. A snapshot cut short
        t.join(timeout=max(0, deadline - time.monotonic()))   # leaves the server copy as it was.
    if mqtt:
        mqtt.close()


if __name__ == '__main__':
    main()
