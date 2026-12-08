#!/usr/bin/env python3
"""Check config.py against what the code reads, before it fails at runtime.

    python3 check_config.py      # lists problems; exit status 1 if there are errors

The daemon also runs it at start: problems go to the journal, and errors are emailed once.
Errors are settings the code will crash on or silently not use (Dec 2026: moving camp and quest to
the current code hit a missing radon_sensors, site_display_name and s3_bucket one at a time).
Warnings are likely mistakes: unknown keys (typos), settings that have no effect.

A sensor section is required when its RRD exists in database/ (humidity.rrd needs humidity_sensors,
and so on); an optional library is required when the setting that uses it is there.
"""
import importlib.util
import os
import re
import sys

DIR = os.path.dirname(os.path.realpath(__file__))

SENSOR_SECTIONS = ['temp_sensors', 'humidity_sensors', 'pressure_sensors', 'radon_sensors',
                   'lake_temp_sensors', 'wind_speed_sensors']
KNOWN_TOP = set(SENSOR_SECTIONS) | {
    'site_display_name', 'alert_repeat_hours', 'alert_hysteresis', 'radon_sensors_disabled',
    'lake_temp_sensors_disabled', 'gmail', 'ntfy', 's3', 's3_bucket', 's3_prefix', 'high_resolution', 'mqtt',
    'remote', 'backup', 'png_graphs', 'linked_charts', 'site', 'daily_basement_heat_cost',
    # runtime flags: kept in database/state.json since Dec 2026; a value here is the starting value
    'lake_calm_in_alarm', 'lake_glass_in_alarm', 'lake_temp_buoy_offline', 'thermostat_away', 'thermostat_out',
}
KNOWN_SITE = {'title', 'description', 'url', 'image', 'timezone', 'header_html'}
KNOWN_BACKUP = {'minute', 'snapshot_weekday', 'snapshot_hour', 'bwlimit_kbps', 'alert_after_failures'}
CHART_IDS = {'temp', 'lake_temp', 'humidity', 'wind_speed', 'pressure', 'radon'}
# section -> the RRD whose presence means the code reads that section every run
SECTION_RRD = {'humidity_sensors': 'humidity.rrd', 'pressure_sensors': 'pressure.rrd',
               'radon_sensors': 'radon.rrd', 'lake_temp_sensors': 'lake_temp.rrd',
               'wind_speed_sensors': 'lake_temp.rrd'}


def installed(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def check(config, database_dir=None):
    """Returns (errors, warnings), each a list of strings."""
    database_dir = database_dir or os.path.join(DIR, 'database')
    errors, warnings = [], []
    has_rrd = lambda name: os.path.isfile(os.path.join(database_dir, name))

    for key in sorted(set(config) - KNOWN_TOP):
        warnings.append("unknown setting '%s' (a typo?)" % key)

    # sensors
    temp = config.get('temp_sensors')
    if not isinstance(temp, dict) or not temp:
        errors.append("temp_sensors is missing or empty")
    disabled_by_switch = {
        'radon_sensors': config.get('radon_sensors_disabled', False),
        'lake_temp_sensors': config.get('lake_temp_sensors_disabled', True),
        'wind_speed_sensors': config.get('lake_temp_sensors_disabled', True),
    }
    for section in SENSOR_SECTIONS:
        sensors = config.get(section)
        rrd = SECTION_RRD.get(section)
        if sensors is None:
            if rrd and has_rrd(rrd) and not disabled_by_switch.get(section, False):
                errors.append("database/%s exists but %s is missing" % (rrd, section))
            continue
        if not isinstance(sensors, dict):
            errors.append("%s should be a dict of sensors" % section)
            continue
        for sid, s in sensors.items():
            where = "%s[%r]" % (section, sid)
            if not isinstance(s, dict):
                errors.append("%s should be a dict" % where)
                continue
            if 'name' not in s:
                errors.append("%s has no 'name'" % where)
            if section != 'temp_sensors' or 'rrd_order' in s:   # temp sensors without rrd_order aren't graphed
                for field in ('ds_name', 'rrd_order', 'display_order'):
                    if field not in s:
                        errors.append("%s has no '%s'" % (where, field))
                if 'color' not in s:
                    warnings.append("%s has no 'color' (charts use grey)" % where)
            if s.get('thermostat_enabled'):
                for field in ('heat_smart_plug_ip', 'thermostat_target', 'thermostat_temp_variance'):
                    if field not in s:
                        errors.append("%s has thermostat_enabled but no '%s'" % (where, field))
                if not installed('pyHS100'):
                    errors.append("%s has thermostat_enabled but pyHS100 isn't installed (requirements-optional.txt)" % where)

    if config.get('pressure_sensors') and has_rrd('pressure.rrd') and not installed('adafruit_bmp280'):
        errors.append("pressure sensors need adafruit-circuitpython-bmp280 (requirements-optional.txt)")
    if (config.get('radon_sensors') and has_rrd('radon.rrd') and not config.get('radon_sensors_disabled', False)
            and not installed('bluepy')):
        errors.append("radon sensors need bluepy (requirements-optional.txt)")

    # uploads
    if not config.get('s3_bucket'):
        errors.append("s3_bucket is missing (the bucket the charts and page are uploaded to)")
    prefix = config.get('s3_prefix', '')
    if not isinstance(prefix, str):
        errors.append("s3_prefix should be a string like 'quest/'")
    elif prefix.startswith('/'):
        warnings.append("s3_prefix starts with '/' (it's ignored, but write it as 'quest/')")
    png = config.get('png_graphs', True)
    if not (isinstance(png, bool) or (isinstance(png, list) and all(isinstance(p, str) for p in png))):
        errors.append("png_graphs should be True, False or a list of PNG file names")
    linked = config.get('linked_charts', {})
    if not isinstance(linked, dict):
        errors.append("linked_charts should be a dict {chart id: https URL}")
    else:
        for chart, url in linked.items():
            if chart not in CHART_IDS:
                warnings.append("linked_charts: unknown chart '%s' (ignored); charts are %s" % (chart, ', '.join(sorted(CHART_IDS))))
            if not (isinstance(url, str) and url.startswith('https://')):
                warnings.append("linked_charts['%s']: the URL must start with https:// (ignored)" % chart)
    site = config.get('site', {})
    if not isinstance(site, dict):
        errors.append("site should be a dict")
    else:
        for key in sorted(set(site) - KNOWN_SITE):
            warnings.append("site: unknown setting '%s' (a typo?)" % key)
    if 'site_display_name' not in config:
        if 'mqtt' in config:
            errors.append("site_display_name is missing (it names the MQTT topics)")
        else:
            warnings.append("site_display_name is missing (page title and alerts fall back to 'temperaturePi')")

    # alerts
    gmail = config.get('gmail')
    if gmail is not None:
        for field in ('username', 'password', 'from_address', 'to_addresses', 'site_url'):
            if field not in gmail:
                errors.append("gmail has no '%s' (alert emails would fail)" % field)
    ntfy = config.get('ntfy')
    if ntfy is not None:
        url = ntfy.get('url') if isinstance(ntfy, dict) else None
        if not (isinstance(url, str) and re.match(r'^https?://[^/]+/[^/]+/?$', url)):
            errors.append("ntfy needs a 'url' like 'https://ntfy.sh/<topic>' (alerts would fail)")
    if gmail is None and ntfy is None:
        warnings.append("no ntfy or gmail settings: alerts are only written to the journal")
    for key in ('alert_repeat_hours', 'alert_hysteresis'):
        if key in config and not isinstance(config[key], (int, float)):
            errors.append("%s should be a number" % key)

    # MQTT and the fast readings
    mqtt = config.get('mqtt')
    if mqtt is not None:
        if not isinstance(mqtt, dict) or 'host' not in mqtt:
            errors.append("mqtt has no 'host'")
        elif not installed('paho'):
            errors.append("mqtt needs paho-mqtt (requirements-optional.txt)")
    high_res = config.get('high_resolution')
    if high_res is not None:
        if not isinstance(high_res, dict) or 'sensors' not in high_res:
            errors.append("high_resolution has no 'sensors'")
        if not (mqtt and 'host' in mqtt):
            warnings.append("high_resolution does nothing without mqtt (the fast readings are only published)")

    # backup
    remote = config.get('remote')
    if remote is not None:
        for field in ('host', 'user', 'path'):
            if field not in remote:
                errors.append("remote has no '%s' (backups would fail)" % field)
    else:
        warnings.append("no remote settings: the database isn't backed up")
    for key in sorted(set(config.get('backup') or {}) - KNOWN_BACKUP):
        warnings.append("backup: unknown setting '%s' (a typo?)" % key)

    return errors, warnings


def report(errors, warnings):
    lines = ['config error: ' + e for e in errors] + ['config warning: ' + w for w in warnings]
    return '\n'.join(lines) or 'config.py: no problems found'


if __name__ == '__main__':
    from config import config
    errors, warnings = check(config)
    print(report(errors, warnings))
    sys.exit(1 if errors else 0)
