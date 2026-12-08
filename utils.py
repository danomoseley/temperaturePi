#!/usr/bin/env python3

from config import config
import json
import re
import smtplib
import threading
import time
import sqlite3
from contextlib import contextmanager
from datetime import datetime
import sys, os, traceback
from subprocess import getstatusoutput

NTFY_PRIORITIES = {'min': 1, 'low': 2, 'default': 3, 'high': 4, 'urgent': 5}

def alertsConfigured():
    """True if config.py has somewhere to send alerts (ntfy and/or gmail)."""
    return 'ntfy' in config or 'gmail' in config

def siteUrl():
    """The site's page, linked from alerts: config['site']['url'], else the old gmail site_url."""
    return config.get('site', {}).get('url') or config.get('gmail', {}).get('site_url')

def sendAlert(lines, priority='high'):
    """Send an alert to every channel config.py has: ntfy (config['ntfy']) and/or email
    (config['gmail']). The first line is the title. priority (ntfy only): 'high' for problems,
    'default' for good news (the lake is calm, a recovery). Returns True if any channel took it;
    False also when none is configured."""
    sent = False
    if 'ntfy' in config:
        sent = _sendNtfy(lines, priority) or sent
    if 'gmail' in config:
        sent = _sendEmail(lines) or sent
    return sent

def _sendNtfy(lines, priority):
    """config['ntfy'] = {'url': 'https://ntfy.sh/<topic>', 'token': optional access token}."""
    import urllib.request
    url = config['ntfy']['url'].rstrip('/')
    server, topic = url.rsplit('/', 1)
    site = config.get('site_display_name', 'temperaturePi')
    body = {'topic': topic, 'title': '%s: %s' % (site, lines[0]),
            'message': '\n'.join(lines[1:]) or lines[0],
            'priority': NTFY_PRIORITIES.get(priority, 4), 'tags': ['thermometer']}
    if siteUrl():
        body['click'] = siteUrl()
    headers = {'Content-Type': 'application/json'}
    if config['ntfy'].get('token'):
        headers['Authorization'] = 'Bearer ' + config['ntfy']['token']
    try:
        # JSON publishing (POST to the server root) keeps non-ASCII text intact; headers can't.
        request = urllib.request.Request(server, data=json.dumps(body).encode(), headers=headers)
        urllib.request.urlopen(request, timeout=30).close()
        return True
    except Exception as e:
        print('ntfy error: %s: %s' % (type(e).__name__, e))
        return False

def _sendEmail(errors):
    """Email the list of lines; the first line is the subject. Returns True if it was sent."""
    username = config['gmail']['username']
    password = config['gmail']['password']

    d = datetime.now().strftime("%m/%d/%Y, %H:%M:%S.%f")

    msg = "Subject: [ALERT] %s\n\n%s\n\n%s\n\n%s" % (errors[0], "\n".join(errors), config['gmail'].get('site_url', ''), d)
    fromaddr = config['gmail']['from_address']
    toaddrs = config['gmail']['to_addresses']

    try:
        server = smtplib.SMTP('smtp.gmail.com', 587, timeout=30)
        server.starttls()
        server.login(username,password)
        server.sendmail(fromaddr, toaddrs, msg)
        server.quit()
        return True
    except Exception as e:
        # Print the real reason (offline, expired app password, ...) instead of hiding it.
        print('SMTP error: %s: %s' % (type(e).__name__, e))
        return False

# Runtime flags the code changes (buoy offline, lake calm alarms, thermostat away/out). They used to be
# written back into config.py, which wiped comments, could overwrite edits made while the daemon ran,
# and left a truncated config.py on a crash mid-write. config.py is now only read.
STATE_PATH = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'database', 'state.json')
_state_lock = threading.Lock()

def _loadState():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def getState(key, default=False):
    """A runtime flag, re-read from the file on every call so separate processes agree (the daemon,
    the hourly cron scripts, away.py). Falls back to config.py, where these flags used to live."""
    state = _loadState()
    if key in state:
        return state[key]
    return config.get(key, default)

def setState(key, value):
    """Set a runtime flag. Written to a temp file and renamed, so a crash can't leave half a file."""
    with _state_lock:
        state = _loadState()
        state[key] = value
        tmp = STATE_PATH + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(state, f, indent=1, sort_keys=True)
        os.replace(tmp, STATE_PATH)

def _alertStatePath():
    DIR = os.path.dirname(os.path.realpath(__file__))
    return os.path.join(DIR, 'database', 'alert_state.json')

def getActiveAlertKeys():
    """Keys of the alerts that have been emailed and haven't recovered yet."""
    try:
        with open(_alertStatePath()) as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()

def processAlerts(alerts, partial=False):
    """Email alerts once instead of on every run.

    alerts is {key: message} for every condition that is true right now. A new key is emailed
    right away; a key that stays active is re-sent every config['alert_repeat_hours'] (default 4);
    when a key goes away, one "Recovered" email is sent. If an email can't be sent (offline), the
    state isn't updated, so it is tried again on the next run.
    partial=True means the check didn't finish (it crashed), so a missing key doesn't mean recovered.
    """
    path = _alertStatePath()
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}

    now = time.time()
    repeat_seconds = config.get('alert_repeat_hours', 4) * 3600
    to_send = [k for k in alerts if k not in state or now - state[k]['sent'] >= repeat_seconds]
    cleared = [] if partial else [k for k in state if k not in alerts]

    if to_send:
        lines = [alerts[k] for k in to_send]
        others = [alerts[k] for k in alerts if k not in to_send]
        if others:
            lines += ['', 'Still active:'] + others
        if sendAlert(lines):
            for k in to_send:
                state[k] = {'sent': now, 'message': alerts[k]}

    if cleared:
        lines = ['Recovered: %s' % state[k]['message'] for k in cleared]
        if alerts:
            lines += ['', 'Still active:'] + list(alerts.values())
        if sendAlert(lines, priority='default' if not alerts else 'high'):
            for k in cleared:
                del state[k]

    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)

def convert_c_to_f(temp_c):
    return 9.0/5.0 * float(temp_c) + 32.0

def getExceptionInfo(e):
    exc_type, exc_obj, exc_tb = sys.exc_info()
    path = exc_tb.tb_frame.f_code.co_filename
    fname = os.path.split(path)[1]
    fdir = os.path.split(os.path.dirname(path))[1]
    return str(e)+'\n'+''.join(traceback.format_tb(exc_tb))

DB_PATH = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'database', 'sensor_values.db')
# Seconds to wait for another connection (a backup, an ad-hoc query) to release the database before a
# write gives up; sqlite3's default is 5.
DB_TIMEOUT = 30

# Schema changes: migrations/NNN_description.sql, applied in order when the database is opened.
# PRAGMA user_version records the last one applied (0 = sensor_values_schema.sql as it was before
# migrations existed). See migrations/README.md.
MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'migrations')
_MIGRATION_RE = re.compile(r'^(\d+)_[\w.-]+\.sql$')

def migrations():
    """[(version, path)] of migrations/NNN_*.sql, in order."""
    found = {}
    try:
        names = os.listdir(MIGRATIONS_DIR)
    except FileNotFoundError:
        return []
    for name in names:
        m = _MIGRATION_RE.match(name)
        if m:
            version = int(m.group(1))
            if version in found:
                raise ValueError('two migrations numbered %d: %s, %s' % (version, os.path.basename(found[version]), name))
            found[version] = os.path.join(MIGRATIONS_DIR, name)
    return sorted(found.items())

def latestSchemaVersion():
    found = migrations()
    return found[-1][0] if found else 0

def migrationScript(version, path):
    """The migration's SQL plus the user_version bump, for running inside a transaction."""
    with open(path) as f:
        sql = f.read()
    return '%s\n;\nPRAGMA user_version = %d;\n' % (sql, version)

def migrate(conn):
    """Apply the migrations newer than the database's user_version, each in its own transaction (a
    failing one changes nothing). Returns the versions applied."""
    applied = []
    current = conn.execute('PRAGMA user_version').fetchone()[0]
    for version, path in migrations():
        if version <= current:
            continue
        try:
            conn.executescript('BEGIN;\n' + migrationScript(version, path) + 'COMMIT;\n')
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        applied.append(version)
    return applied

def _hasSchema(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sensor_readings'").fetchone()

class dbConnection(object):
    """The process-wide connection. The daemon keeps it open for days, so writes must go through
    dbWrite(): a failed commit left without a rollback keeps the write lock and locks everyone else out."""
    conn = None

    def __new__(cls):
        if cls.conn is None:
            cls.conn = sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT)
            useWal(cls.conn)
            if _hasSchema(cls.conn):    # a new database gets them from temperature.provisionDatabase()
                try:
                    for version in migrate(cls.conn):
                        print('Applied database migration %d' % version, flush=True)
                except Exception as e:
                    # Keep recording readings with the old schema; email so someone fixes the migration.
                    message = 'Database migration failed: %s' % e
                    print(message + '\n' + traceback.format_exc(), flush=True)
                    sendAlert([message, 'Readings are still recorded; the migration is retried when '
                                    'the service restarts.'])

        return cls.conn

def useWal(conn):
    """Switch the database file to write-ahead logging (it stays that way). With the default rollback
    journal a long read (the backup, an ad-hoc query) blocks the 5-minute writes; in WAL mode readers
    and the writer don't wait for each other. Returns the journal mode now in effect."""
    try:
        return conn.execute('PRAGMA journal_mode=WAL').fetchone()[0]
    except sqlite3.OperationalError as e:
        # Busy (another connection has it open in rollback mode); try again on the next start.
        print('Could not switch the database to WAL: %s' % e, flush=True)
        return None

@contextmanager
def dbWrite():
    """with dbWrite() as cur: ... commits at the end, or rolls back if anything (the commit included) fails."""
    conn = dbConnection()
    try:
        yield conn.cursor()
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

def writeReadingsToRrd(rrd_filename, sensors_config, readings):
    errors = []
    try:
        values = ['NaN']*len(sensors_config)

        for sensor_id in sensors_config:
            rrd_order = sensors_config[sensor_id]['rrd_order']
            if sensor_id in readings:
                values[rrd_order-1] = readings[sensor_id][0]

        DIR = os.path.dirname(os.path.realpath(__file__))
        rrd_path = os.path.join(DIR, 'database', rrd_filename)
        rrd_data = ':'.join(map(str, values))
        command = '/usr/bin/rrdtool update %s N:%s' % (rrd_path, rrd_data)
        status, message = getstatusoutput(command)
        if status != 0:
            errors.append('Error running %s - %d - %s' % (command, status, message))
    except Exception as e:
        errors.append(getExceptionInfo(e))

    return errors

