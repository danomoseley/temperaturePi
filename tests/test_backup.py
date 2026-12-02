"""backup_db: the hourly incremental and the snapshot, against a "server" that is a local directory.

The server commands are the real ones (sqlite3, rsync, sh); only ssh is replaced by running them
locally, so these tests need the sqlite3 and rsync programs.
"""
import math
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from tests import support
import backup_db
import utils


MIDDAY = datetime(2026, 12, 2, 10, 17)
NIGHT = datetime(2026, 12, 3, 4, 17)


class LocalRemote(backup_db.Remote):
    """The server is a directory on this machine; commands run in sh instead of over ssh."""

    def run(self, command, input=None, timeout=600):
        self.commands.append(command)
        return self._check(command, subprocess.run(['sh', '-c', command], input=input, capture_output=True,
                                                   text=True, timeout=timeout))

    def dest(self, path):
        return path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@unittest.skipUnless(shutil.which('sqlite3') and shutil.which('rsync'), 'needs the sqlite3 and rsync programs')
class BackupTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pi = os.path.join(tmp.name, 'pi')
        self.server = os.path.join(tmp.name, 'server')
        os.makedirs(os.path.join(self.pi, 'database'))
        self.db = os.path.join(self.pi, 'database', 'sensor_values.db')
        for name, value in [('DIR', self.pi), ('SNAPSHOT_PATH', os.path.join(self.pi, '.backup_snapshot.db'))]:
            p = mock.patch.object(backup_db, name, value)
            p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(utils, 'DB_PATH', self.db)
        p.start(); self.addCleanup(p.stop)

        with open(os.path.join(self.pi, 'config.py'), 'w') as f:
            f.write('config = {}\n')
        with open(os.path.join(self.pi, 'database', 'temp.rrd'), 'wb') as f:
            f.write(b'rrd')
        self.conn = sqlite3.connect(self.db, isolation_level=None)   # stands in for the daemon
        self.conn.execute('PRAGMA journal_mode=WAL')
        with open(os.path.join(support.ROOT, 'sensor_values_schema.sql')) as f:
            self.conn.executescript(f.read())
        self.conn.execute("INSERT INTO sensors (serial_code, name) VALUES ('28-well', 'Well Pipe')")
        self.add(10)
        self.addCleanup(self.conn.close)
        self.remote = LocalRemote('host', 'user', self.server)
        self.remote.commands = []

    def add(self, n, value=40.5):
        self.conn.execute('BEGIN')
        for i in range(n):
            self.conn.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (1, ?)', (value + i,))
        self.conn.execute('COMMIT')

    def server_db(self):
        return os.path.join(self.server, 'database', 'sensor_values.db')

    def rows(self, path, sql='SELECT id, sensor_id, value, timestamp, deleted FROM sensor_readings ORDER BY id'):
        conn = sqlite3.connect(path)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def assertServerMatches(self):
        self.assertEqual(self.rows(self.server_db()), self.rows(self.db))
        self.assertEqual(self.rows(self.server_db(), 'SELECT * FROM sensors ORDER BY id'),
                         self.rows(self.db, 'SELECT * FROM sensors ORDER BY id'))

    def test_first_run_takes_a_snapshot(self):
        summary = backup_db.backup(self.remote)
        self.assertIn('snapshot (no copy on the server)', summary)
        self.assertServerMatches()
        self.assertEqual(self.rows(self.server_db(), 'PRAGMA journal_mode'), [('delete',)])
        with open(os.path.join(self.server, 'database', 'temp.rrd'), 'rb') as f:
            self.assertEqual(f.read(), b'rrd')
        self.assertTrue(os.path.exists(os.path.join(self.server, 'config.py')))
        self.assertFalse(os.path.exists(backup_db.SNAPSHOT_PATH))
        self.assertFalse(os.path.exists(self.server_db() + '.incoming'))

    def test_incremental_sends_only_new_rows(self):
        backup_db.backup(self.remote)
        self.add(5)
        self.conn.execute("UPDATE sensors SET name = 'Dan''s \"well\"' WHERE id = 1")   # quoting
        self.conn.execute("INSERT INTO sensors (serial_code, name) VALUES ('28-new', 'New')")
        summary = backup_db.backup(self.remote)
        self.assertIn('sent 5 readings (up to id 15)', summary)
        self.assertServerMatches()
        script = backup_db.incrementScript(self.conn, 10)[0]
        self.assertEqual(script.count('INSERT INTO "sensor_readings"'), 5)

        self.assertIn('sent 0 readings', backup_db.backup(self.remote))
        self.assertServerMatches()

    def test_values_round_trip(self):
        self.conn.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (1, ?)', (0.1 + 0.2,))
        self.conn.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (1, ?)', (-1e-300,))
        backup_db.backup(self.remote)
        self.add(1)
        self.conn.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (1, ?)', (1234567.891011,))
        backup_db.backup(self.remote)
        self.assertServerMatches()

    def test_schema_changed_by_hand_waits_for_the_night_snapshot(self):
        backup_db.backup(self.remote)
        self.conn.execute('ALTER TABLE sensors ADD COLUMN unit text')
        self.conn.execute('CREATE TABLE notes (id integer primary key, body text)')
        self.conn.execute("INSERT INTO notes (body) VALUES ('hi')")
        self.add(2)
        summary = backup_db.backup(self.remote, now=MIDDAY)
        self.assertIn('waits for the 04:17 snapshot (schema changed outside migrations)', summary)
        self.assertFalse(os.path.exists(self.server_db() + '.prev'))
        self.assertEqual(len(self.rows(self.server_db())), 10)            # untouched until then
        summary = backup_db.backup(self.remote, now=NIGHT)
        self.assertIn('snapshot (schema changed outside migrations)', summary)
        self.assertEqual(self.rows(self.server_db(), 'SELECT body FROM notes'), [('hi',)])
        self.assertTrue(os.path.exists(self.server_db() + '.prev'))
        self.assertIn('sent 0 readings', backup_db.backup(self.remote, now=MIDDAY))   # schemas match again

    def migrations(self, files):
        d = os.path.join(self.pi, 'migrations')
        os.makedirs(d, exist_ok=True)
        for name, sql in files.items():
            with open(os.path.join(d, name), 'w') as f:
                f.write(sql)
        p = mock.patch.object(utils, 'MIGRATIONS_DIR', d)
        p.start(); self.addCleanup(p.stop)

    def version(self, path):
        return self.rows(path, 'PRAGMA user_version')[0][0]

    def test_migrations_are_replayed_on_the_server_copy(self):
        backup_db.backup(self.remote)
        self.migrations({
            '001_quality.sql': 'ALTER TABLE sensor_readings ADD COLUMN quality integer NOT NULL DEFAULT 0;\n'
                               'UPDATE sensor_readings SET quality = 1 WHERE value > 45;',
            '002_timestamp_index.sql': 'CREATE INDEX idx_sensor_readings_timestamp ON sensor_readings (timestamp);',
        })
        self.add(2)                                   # rows the server hasn't had, from before the migration
        self.assertEqual(utils.migrate(self.conn), [1, 2])
        self.conn.execute('INSERT INTO sensor_readings (sensor_id, value, quality) VALUES (1, 50.0, 2)')
        summary = backup_db.backup(self.remote, now=MIDDAY)
        self.assertIn('sent 3 readings (up to id 13)', summary)
        self.assertIn('applied migrations 1, 2', summary)
        self.assertFalse(os.path.exists(self.server_db() + '.prev'))       # no snapshot
        self.assertEqual(self.version(self.server_db()), 2)
        all_columns = 'SELECT * FROM sensor_readings ORDER BY id'
        self.assertEqual(self.rows(self.server_db(), all_columns), self.rows(self.db, all_columns))
        conn = sqlite3.connect(self.db)
        self.assertEqual(backup_db.remoteStatus(self.remote).schema, backup_db.localSchema(conn))
        conn.close()
        self.assertIn('sent 0 readings', backup_db.backup(self.remote, now=MIDDAY))

    def test_snapshot_keeps_the_schema_version(self):
        self.migrations({'001_units.sql': 'ALTER TABLE sensors ADD COLUMN unit text;'})
        utils.migrate(self.conn)
        backup_db.backup(self.remote)
        self.assertEqual(self.version(self.server_db()), 1)
        self.assertIn('sent 0 readings', backup_db.backup(self.remote, now=MIDDAY))

    def test_missing_migration_files_wait_for_a_snapshot(self):
        backup_db.backup(self.remote)
        self.conn.execute('PRAGMA user_version = 3')     # e.g. code older than the database
        self.assertIn('migration files for versions 1-3 are missing', backup_db.backup(self.remote, now=MIDDAY))

    def test_failed_night_snapshot_counts_as_a_failure_while_waiting(self):
        backup_db.backup(self.remote)
        self.conn.execute('ALTER TABLE sensors ADD COLUMN unit text')
        with mock.patch.object(backup_db, 'snapshot', side_effect=backup_db.BackupError('disk full')):
            with self.assertRaises(backup_db.BackupError):
                backup_db.backup(self.remote, now=NIGHT)
        with self.assertRaisesRegex(backup_db.BackupError, 'the last one failed: disk full'):
            backup_db.backup(self.remote, now=MIDDAY)
        backup_db.backup(self.remote, now=NIGHT)
        self.assertIn('sent 0 readings', backup_db.backup(self.remote, now=MIDDAY))
        self.conn.execute('CREATE TABLE notes (body text)')   # the next one waits quietly again
        self.assertIn('waits for the 04:17 snapshot', backup_db.backup(self.remote, now=MIDDAY))

    def test_server_at_a_newer_schema_version_waits_for_a_snapshot(self):
        backup_db.backup(self.remote)
        conn = sqlite3.connect(self.server_db())
        conn.execute('PRAGMA user_version = 4')
        conn.close()
        self.assertIn('server copy is at schema version 4, the Pi at 0', backup_db.backup(self.remote, now=MIDDAY))

    def test_corrupt_server_copy_is_replaced(self):
        self.add(3000)   # enough pages to damage one in the middle
        backup_db.backup(self.remote)
        with open(self.server_db(), 'r+b') as f:
            f.seek(4096 * 5)
            f.write(b'\xff' * 4096)
        with mock.patch.object(utils, 'getState', return_value=0):
            summary = backup_db.backup(self.remote)
        self.assertRegex(summary, r'snapshot \(server copy (failed quick_check|unreadable)')
        self.assertServerMatches()

    def test_server_ahead_takes_a_snapshot(self):
        backup_db.backup(self.remote)
        self.conn.execute('DELETE FROM sensor_readings WHERE id > 8')   # e.g. the Pi's DB was restored
        self.assertIn('waits for the 04:17 snapshot (server copy is ahead', backup_db.backup(self.remote, now=MIDDAY))
        self.assertIn('snapshot (server copy is ahead', backup_db.backup(self.remote, now=NIGHT))
        self.assertServerMatches()

    def test_urgent_snapshot_is_not_retried_every_hour(self):
        backup_db.backup(self.remote)                 # records the attempt time
        os.remove(self.server_db())
        with self.assertRaisesRegex(backup_db.BackupError, 'needs a snapshot \\(no copy on the server\\)'):
            backup_db.backup(self.remote)
        self.assertIn('scheduled', backup_db.backup(self.remote, full=True))   # a scheduled one still runs

    def test_failed_update_leaves_the_server_copy_unchanged(self):
        backup_db.backup(self.remote)
        before = self.rows(self.server_db())
        self.add(4)
        real = backup_db.incrementScript

        def broken(conn, after_id, migrations=()):
            script, sent, last_id = real(conn, after_id, migrations)
            return script.replace('COMMIT;', 'INSERT INTO nope VALUES (1);\nCOMMIT;'), sent, last_id
        with mock.patch.object(backup_db, 'incrementScript', broken):
            with self.assertRaises(backup_db.BackupError):
                backup_db.backup(self.remote)
        self.assertEqual(self.rows(self.server_db()), before)
        self.assertIn('sent 4 readings', backup_db.backup(self.remote))
        self.assertServerMatches()

    def test_update_that_does_not_land_is_an_error(self):
        backup_db.backup(self.remote)
        self.add(2)
        real = backup_db.incrementScript

        def lossy(conn, after_id, migrations=()):
            script, sent, last_id = real(conn, after_id, migrations)
            kept = [l for l in script.split('\n') if not l.startswith('INSERT INTO "sensor_readings"')]
            return '\n'.join(kept), sent, last_id
        with mock.patch.object(backup_db, 'incrementScript', lossy):
            with self.assertRaisesRegex(backup_db.BackupError, 'expected 12'):
                backup_db.backup(self.remote)

    def test_writes_continue_during_a_snapshot(self):
        """VACUUM INTO reads in WAL mode, so the daemon's writes aren't blocked by it."""
        self.add(2000)
        writer = sqlite3.connect(self.db, timeout=0.1)
        real = backup_db.Remote.rsync

        def rsync_and_write(remote, args, timeout=600):
            writer.execute('INSERT INTO sensor_readings (sensor_id, value) VALUES (1, 99.0)')
            writer.commit()
            return real(remote, args, timeout)
        with mock.patch.object(LocalRemote, 'rsync', rsync_and_write):
            backup_db.backup(self.remote, full=True)
        writer.close()
        self.assertIn('sent 1 readings', backup_db.backup(self.remote))   # the row written meanwhile
        self.assertServerMatches()


class BackupJobTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.logged = []
        self.job = backup_db.BackupJob(mock.Mock(target='user@host'), self.logged.append)

    def test_alerts_after_repeated_failures_then_recovers(self):
        with mock.patch.object(backup_db, 'backup', side_effect=backup_db.BackupError('no route')), \
             mock.patch.object(utils, 'sendAlertEmail', return_value=True) as email:
            for _ in range(4):
                self.assertFalse(self.job.run(datetime(2026, 12, 2, 10, 17)))
        self.assertEqual(email.call_count, 1)                 # once, on the 3rd failure
        self.assertIn('failing (3 times in a row)', email.call_args[0][0][0])
        with mock.patch.object(backup_db, 'backup', return_value='sent 1 readings'), \
             mock.patch.object(utils, 'sendAlertEmail', return_value=True) as email:
            self.assertTrue(self.job.run(datetime(2026, 12, 2, 14, 17)))
            self.job.run(datetime(2026, 12, 2, 15, 17))
        self.assertEqual(email.call_count, 1)
        self.assertIn('Recovered', email.call_args[0][0][0])
        self.assertEqual(self.logged[-1], 'backup: sent 1 readings')

    def test_no_scheduled_snapshot_by_default(self):
        self.assertFalse(backup_db.isSnapshotTime(datetime(2026, 12, 6, 4, 17)))

    def test_scheduled_snapshot(self):
        support.reset_config(backup={'snapshot_weekday': 6})
        with mock.patch.object(backup_db, 'backup', return_value='ok') as run:
            self.job.run(datetime(2026, 12, 6, 4, 17))    # Sunday 04:17
            self.job.run(datetime(2026, 12, 6, 5, 17))
            self.job.run(datetime(2026, 12, 7, 4, 17))    # Monday
        self.assertEqual([c.kwargs['full'] for c in run.call_args_list], [True, False, False])

    def test_snapshot_schedule_is_configurable(self):
        support.reset_config(backup={'snapshot_weekday': None})
        self.assertFalse(backup_db.isSnapshotTime(datetime(2026, 12, 6, 4, 17)))
        support.reset_config(backup={'snapshot_weekday': 2, 'snapshot_hour': 1})
        self.assertTrue(backup_db.isSnapshotTime(datetime(2026, 12, 2, 1, 17)))


class RemoteCommandTest(unittest.TestCase):
    def test_commands_share_one_connection_with_a_cheap_key_exchange(self):
        remote = backup_db.Remote('host', 'user', '/backups/site/')
        with mock.patch.object(backup_db.subprocess, 'run',
                               return_value=mock.Mock(returncode=0, stdout='ok\n', stderr='')) as run:
            with remote:
                remote.run('true')
                remote.rsync(['a', remote.dest('/b')])
        master, command, rsync, close = [c.args[0] for c in run.call_args_list]
        self.assertIn('ControlMaster=yes', master)
        self.assertIn('-f', master)
        self.assertEqual(run.call_args_list[0].kwargs['stderr'], backup_db.subprocess.DEVNULL)
        control = [a for a in master if a.startswith('ControlPath=')]
        self.assertEqual(len(control), 1)
        self.assertIn(control[0], command)
        self.assertIn(control[0], rsync[2])
        self.assertTrue(any(a.startswith('KexAlgorithms=curve25519') for a in command))
        self.assertEqual(rsync[:2], ['rsync', '-e'])
        self.assertEqual(rsync[-1], 'user@host:/b')
        self.assertEqual(close[-3:], ['-O', 'exit', 'user@host'])


class SqlLiteralTest(unittest.TestCase):
    def test_literals(self):
        self.assertEqual(backup_db.sqlLiteral(None), 'NULL')
        self.assertEqual(backup_db.sqlLiteral(3), '3')
        self.assertEqual(backup_db.sqlLiteral("it's"), "'it''s'")
        self.assertEqual(backup_db.sqlLiteral(b'\x01\xff'), "X'01ff'")
        self.assertEqual(backup_db.sqlLiteral(float('inf')), '9e999')
        # repr() is the shortest exact decimal; SQLite 3.43+ (the server parses the inserts) reads it
        # back bit-exact, older versions (3.40 on the Pi) can be one unit in the last place off.
        conn = sqlite3.connect(':memory:')
        for v in [0.1 + 0.2, 1e-300, -2.5, 12345678.9, 63.836600000000004]:
            self.assertTrue(math.isclose(conn.execute('SELECT ' + backup_db.sqlLiteral(v)).fetchone()[0], v,
                                         rel_tol=1e-15))


if __name__ == '__main__':
    unittest.main()
