#!/usr/bin/env python3
"""Back up database/ and config.py to the server in config['remote'].

The old job rsynced the live 1 GB sensor_values.db every hour: rsync read and checksummed the whole
file on the Pi to send a few KB, and copied it while the 5-minute run was writing, which left a
corrupt copy on the server. Instead:

  hourly (incremental) - the small files (RRDs, state, config.py) by rsync; then the sensor_readings
      rows newer than the server copy's max(id), plus the other (small) tables in full, applied to
      the server copy in one sqlite3 transaction over ssh. A few KB, a few seconds.
  snapshot - a consistent copy made with VACUUM INTO (WAL mode, so it doesn't block the 5-minute
      writes), copied over, checked with PRAGMA quick_check on the server, then swapped in; the
      copy it replaces is kept as sensor_values.db.prev. Taken instead of an incremental whenever the
      server copy is missing, fails quick_check, has a different schema (a new table or column), is
      ahead of the Pi, or is too far behind. On a Pi 1 it takes ~25 minutes for 1 GB and slows the
      5-minute runs meanwhile, so it isn't scheduled by default. The incremental can't see edits to
      old rows; after changing old rows by hand, run backup_db.py --full.

The server needs ssh access for config['remote']['user'], plus sqlite3 and rsync. With sqlite3 3.43
or newer there, readings are copied bit-exact; older versions can be off in the last binary digit.

config:
    'remote': {'host': '192.168.2.25', 'user': '...', 'path': '/backups/redcamp/'},
    'backup': {                  # optional; these are the defaults
        'minute': 17,            # hourly run at HH:17, between the 5-minute runs
        'snapshot_weekday': None,  # 0 = Monday ... 6 = Sunday for a weekly one; None = only when needed
        'snapshot_hour': 4,
        'bwlimit_kbps': 2000,    # rsync --bwlimit for the snapshot copy; 0 = no limit
        'alert_after_failures': 3,
        'ssh_options': [...],    # replaces SSH_OPTIONS below
    }

The daemon runs it (temperaturepi_daemon.py). By hand: backup_db.py [--full]
"""
import math
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback

from config import config
import utils

DIR = os.path.dirname(os.path.realpath(__file__))
DB_NAME = 'sensor_values.db'
# Outside database/, so the small-file rsync never picks up a half-written snapshot.
SNAPSHOT_PATH = os.path.join(DIR, '.backup_snapshot.db')
APPEND_TABLES = ('sensor_readings',)   # only ever appended to: send rows above the server's max(id)
MAX_INCREMENTAL_ROWS = 100000          # ~10 days of readings; further behind, a snapshot is cheaper
SNAPSHOT_RETRY_SECONDS = 6 * 3600      # don't retry a failing needed snapshot every hour
SCHEMA_SQL = ("SELECT type || char(31) || name || char(31) || coalesce(sql, '') FROM sqlite_master "
              "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
# curve25519 instead of OpenSSH 9's default sntrup761 hybrid, which takes ~15 s of CPU on a Pi 1.
SSH_OPTIONS = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=30', '-o', 'ServerAliveInterval=30',
               '-o', 'KexAlgorithms=curve25519-sha256,curve25519-sha256@libssh.org']
DEFAULTS = {'minute': 17, 'snapshot_weekday': None, 'snapshot_hour': 4, 'bwlimit_kbps': 2000,
            'alert_after_failures': 3}


class BackupError(Exception):
    pass


def settings():
    s = dict(DEFAULTS)
    s.update(config.get('backup') or {})
    return s


def isSnapshotTime(now, s=None):
    s = s or settings()
    return (s['snapshot_weekday'] is not None and now.weekday() == s['snapshot_weekday']
            and now.hour == s['snapshot_hour'])


class Remote:
    """The backup server: shell commands over ssh, files over rsync. Use as a context manager so one
    run shares a single ssh connection: on the Pi 1 a connection costs ~1.5 s of CPU even with
    curve25519, and ~15 s with OpenSSH's default post-quantum key exchange."""

    def __init__(self, host, user, path, bwlimit_kbps=0, ssh_options=None):
        self.target = '%s@%s' % (user, host)
        self.path = path
        self.db_dir = os.path.join(path, 'database')
        self.bwlimit_kbps = bwlimit_kbps
        control_path = os.path.join(tempfile.gettempdir(), 'temperaturePi-backup-%d.sock' % os.getpid())
        self.ssh = ['ssh'] + list(ssh_options or SSH_OPTIONS) + ['-o', 'ControlPath=' + control_path]

    def __enter__(self):
        # -f: background after logging in. Its output goes to /dev/null (a pipe would be held open by
        # the background process); if this fails, each command just connects on its own.
        subprocess.run(self.ssh + ['-o', 'ControlMaster=yes', '-o', 'ControlPersist=900', '-f', '-N', self.target],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        return self

    def __exit__(self, *exc):
        subprocess.run(self.ssh + ['-O', 'exit', self.target], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)

    def run(self, command, input=None, timeout=600):
        """Run a shell command line on the server and return its stdout."""
        return self._check(command, subprocess.run(self.ssh + [self.target, command],
                                                   input=input, capture_output=True, text=True,
                                                   timeout=timeout))

    def dest(self, path):
        return '%s:%s' % (self.target, path)

    def rsync(self, args, timeout=600):
        self._check('rsync', subprocess.run(['rsync', '-e', ' '.join(self.ssh)] + args, capture_output=True,
                                            text=True, timeout=timeout))

    @staticmethod
    def _check(what, result):
        if result.returncode != 0:
            raise BackupError('%s failed (exit %d): %s' % (what.split('\n')[0][:120], result.returncode,
                                                          (result.stderr or result.stdout).strip()[-500:]))
        return result.stdout


def remoteFromConfig():
    r = config.get('remote')
    if not r:
        return None
    return Remote(r['host'], r['user'], r['path'], settings()['bwlimit_kbps'], settings().get('ssh_options'))


def localConnection():
    """A separate connection for reading (the daemon's own connection belongs to the slow thread)."""
    return sqlite3.connect(utils.DB_PATH, timeout=utils.DB_TIMEOUT, isolation_level=None)


def localSchema(conn):
    return ''.join(row[0] + '\n' for row in conn.execute(SCHEMA_SQL))


def quoteIdent(name):
    return '"%s"' % name.replace('"', '""')


def sqlLiteral(value):
    if value is None:
        return 'NULL'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isinf(value):
            return '9e999' if value > 0 else '-9e999'
        return repr(value)
    if isinstance(value, bytes):
        return "X'%s'" % value.hex()
    return "'%s'" % str(value).replace("'", "''")


def syncSmallFiles(remote):
    """Everything in database/ except the SQLite files, and config.py."""
    remote.run('mkdir -p %s' % shlex.quote(remote.db_dir))
    remote.rsync(['-a', '--exclude=*.db', '--exclude=*.db-*', os.path.join(DIR, 'database') + '/',
                  remote.dest(remote.db_dir + '/')])
    remote.rsync(['-a', os.path.join(DIR, 'config.py'), remote.dest(remote.path.rstrip('/') + '/')])


class RemoteStatus:
    def __init__(self, problem=None, max_id=None, schema=None):
        self.problem = problem      # why the copy can't take an incremental, or None
        self.max_id = max_id
        self.schema = schema


def remoteStatus(remote):
    db = shlex.quote(DB_NAME)
    sql = shlex.quote('PRAGMA quick_check(1); SELECT coalesce(max(id), 0) FROM sensor_readings; %s;' % SCHEMA_SQL)
    out = remote.run('cd %s 2>/dev/null && test -f %s || { echo MISSING; exit 0; }\n'
                     'sqlite3 -readonly -batch %s %s 2>&1 || echo UNREADABLE'
                     % (shlex.quote(remote.db_dir), db, db, sql))
    lines = out.split('\n')
    if lines[0] == 'MISSING':
        return RemoteStatus('no copy on the server')
    if out.rstrip('\n').endswith('UNREADABLE'):
        return RemoteStatus('server copy unreadable: %s' % out.strip()[:300])
    if lines[0] != 'ok':
        return RemoteStatus('server copy failed quick_check: %s' % lines[0][:300])
    try:
        max_id = int(lines[1])
    except (IndexError, ValueError):
        return RemoteStatus('unexpected reply from the server: %s' % out[:300])
    return RemoteStatus(None, max_id, '\n'.join(lines[2:]))


def incrementScript(conn, after_id):
    """(SQL script, rows sent, max id) bringing a copy at max(id) after_id up to date, read in one
    consistent read transaction."""
    lines = ['BEGIN;']
    sent = 0
    last_id = after_id
    conn.execute('BEGIN')
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                             "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            columns = [r[1] for r in conn.execute('PRAGMA table_info(%s)' % quoteIdent(table))]
            column_list = ', '.join(quoteIdent(c) for c in columns)
            if table in APPEND_TABLES:
                rows = conn.execute('SELECT %s FROM %s WHERE id > ? ORDER BY id' % (column_list, quoteIdent(table)),
                                    (after_id,))
            else:
                lines.append('DELETE FROM %s;' % quoteIdent(table))
                rows = conn.execute('SELECT %s FROM %s' % (column_list, quoteIdent(table)))
            id_index = columns.index('id') if table in APPEND_TABLES else None
            for row in rows:
                lines.append('INSERT INTO %s (%s) VALUES (%s);'
                             % (quoteIdent(table), column_list, ', '.join(sqlLiteral(v) for v in row)))
                if id_index is not None:
                    sent += 1
                    last_id = row[id_index]
    finally:
        conn.execute('COMMIT')
    lines += ['COMMIT;', 'SELECT coalesce(max(id), 0) FROM sensor_readings;', '']
    return '\n'.join(lines), sent, last_id


def sendIncrement(remote, conn, after_id):
    script, sent, last_id = incrementScript(conn, after_id)
    out = remote.run('sqlite3 -bail -batch %s' % shlex.quote(os.path.join(remote.db_dir, DB_NAME)), input=script)
    reported = out.strip().split('\n')[-1] if out.strip() else ''
    if reported != str(last_id):
        raise BackupError('server copy has max(id) %r after the update, expected %d' % (reported, last_id))
    return sent, last_id


def snapshot(remote, conn):
    """Copy a consistent snapshot of the database to the server and swap it in."""
    size = os.path.getsize(utils.DB_PATH)
    free = shutil.disk_usage(os.path.dirname(SNAPSHOT_PATH)).free
    if free < size * 1.1 + 100e6:
        raise BackupError('not enough disk space for a snapshot (%.0f MB free, database %.0f MB)'
                          % (free / 1e6, size / 1e6))
    if os.path.exists(SNAPSHOT_PATH):
        os.remove(SNAPSHOT_PATH)   # left over from an interrupted run; VACUUM INTO needs a new file
    try:
        conn.execute('VACUUM INTO ?', (SNAPSHOT_PATH,))
        incoming = DB_NAME + '.incoming'
        args = ['--whole-file', '--partial']
        if remote.bwlimit_kbps:
            args.append('--bwlimit=%d' % remote.bwlimit_kbps)
        remote.rsync(args + [SNAPSHOT_PATH, remote.dest(os.path.join(remote.db_dir, incoming))], timeout=4 * 3600)
        db, inc = shlex.quote(DB_NAME), shlex.quote(incoming)
        remote.run('cd %s && sqlite3 -batch %s "PRAGMA journal_mode=DELETE;" >/dev/null\n'
                   'check=$(sqlite3 -readonly -batch %s "PRAGMA quick_check(1);")\n'
                   'if [ "$check" != ok ]; then echo "snapshot failed quick_check on the server: $check" >&2; exit 1; fi\n'
                   'if [ -f %s ]; then mv -f %s %s.prev; fi\n'
                   'mv -f %s %s'
                   % (shlex.quote(remote.db_dir), inc, inc, db, db, db, inc, db), timeout=1800)
    finally:
        if os.path.exists(SNAPSHOT_PATH):
            os.remove(SNAPSHOT_PATH)


def backup(remote, full=False):
    """One backup run. Returns a one-line summary; raises BackupError (or OSError, sqlite3.Error)."""
    with remote:
        return _backup(remote, full)


def _backup(remote, full):
    started = time.monotonic()
    syncSmallFiles(remote)
    conn = localConnection()
    try:
        reason = 'scheduled' if full else None
        if not reason:
            status = remoteStatus(remote)
            reason = status.problem
            if not reason and status.schema != localSchema(conn):
                reason = 'schema changed'
            if not reason:
                local_max = conn.execute('SELECT coalesce(max(id), 0) FROM sensor_readings').fetchone()[0]
                if status.max_id > local_max:
                    reason = 'server copy is ahead of the Pi (%d > %d)' % (status.max_id, local_max)
                elif local_max - status.max_id > MAX_INCREMENTAL_ROWS:
                    behind = conn.execute('SELECT count(*) FROM sensor_readings WHERE id > ?',
                                          (status.max_id,)).fetchone()[0]
                    if behind > MAX_INCREMENTAL_ROWS:
                        reason = 'server copy is %d readings behind' % behind
            if reason:
                last_try = utils.getState('backup_snapshot_attempt', 0) or 0
                if time.time() - last_try < SNAPSHOT_RETRY_SECONDS:
                    raise BackupError('server copy needs a snapshot (%s); the last attempt was under %d hours ago'
                                      % (reason, SNAPSHOT_RETRY_SECONDS // 3600))
        if reason:
            utils.setState('backup_snapshot_attempt', time.time())
            snapshot(remote, conn)
            return 'snapshot (%s) in %.0f s' % (reason, time.monotonic() - started)
        sent, last_id = sendIncrement(remote, conn, status.max_id)
        return 'sent %d readings (up to id %d) in %.1f s' % (sent, last_id, time.monotonic() - started)
    finally:
        conn.close()


class BackupJob:
    """The hourly run for the daemon: logs the outcome and emails after repeated failures."""

    def __init__(self, remote, log=print):
        self.remote = remote
        self.log = log
        self.failures = 0
        self.alerted = False

    def run(self, now):
        s = settings()
        try:
            summary = backup(self.remote, full=isSnapshotTime(now, s))
        except Exception as e:
            self.failures += 1
            self.log('backup failed:\n' + traceback.format_exc())
            if self.failures >= s['alert_after_failures'] and not self.alerted:
                self.alerted = utils.sendAlertEmail(['Backup to %s failing (%d times in a row)'
                                                     % (self.remote.target, self.failures), str(e)])
            return False
        self.log('backup: ' + summary)
        if self.alerted and utils.sendAlertEmail(['Recovered: backup to %s works again' % self.remote.target]):
            self.alerted = False
        self.failures = 0
        return True


def main(argv):
    remote = remoteFromConfig()
    if remote is None:
        print("No config['remote'] to back up to")
        return 1
    try:
        print(backup(remote, full='--full' in argv))
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
