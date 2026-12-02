"""Numbered schema migrations (utils.migrate) applied when the database is opened."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from tests import support
import temperature
import utils


def write(directory, name, sql):
    with open(os.path.join(directory, name), 'w') as f:
        f.write(sql)


class MigrationsTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, 'migrations')
        os.makedirs(self.dir)
        self.db = os.path.join(tmp.name, 'sensor_values.db')
        for name, value in [('MIGRATIONS_DIR', self.dir), ('DB_PATH', self.db)]:
            p = mock.patch.object(utils, name, value)
            p.start(); self.addCleanup(p.stop)
        self.saved_conn = utils.dbConnection.conn
        utils.dbConnection.conn = None
        self.addCleanup(self.restore_conn)
        write(self.dir, '001_units.sql', 'ALTER TABLE sensors ADD COLUMN unit text;\n'
                                         "UPDATE sensors SET unit = 'F';\n")
        write(self.dir, '002_timestamp_index.sql',
              'CREATE INDEX idx_sensor_readings_timestamp ON sensor_readings (timestamp);')
        write(self.dir, 'notes.txt', 'not a migration')

    def restore_conn(self):
        if utils.dbConnection.conn is not None:
            utils.dbConnection.conn.close()
        utils.dbConnection.conn = self.saved_conn

    def base_db(self):
        conn = sqlite3.connect(self.db)
        with open(os.path.join(support.ROOT, 'sensor_values_schema.sql')) as f:
            conn.executescript(f.read())
        conn.execute("INSERT INTO sensors (serial_code, name) VALUES ('28-well', 'Well Pipe')")
        conn.commit()
        return conn

    def version(self, conn):
        return conn.execute('PRAGMA user_version').fetchone()[0]

    def test_lists_numbered_files_in_order(self):
        self.assertEqual([v for v, _ in utils.migrations()], [1, 2])
        self.assertEqual(utils.latestSchemaVersion(), 2)

    def test_duplicate_numbers_are_an_error(self):
        write(self.dir, '002_other.sql', 'SELECT 1;')
        with self.assertRaisesRegex(ValueError, 'two migrations numbered 2'):
            utils.migrations()

    def test_applies_pending_migrations_once(self):
        conn = self.base_db()
        self.assertEqual(utils.migrate(conn), [1, 2])
        self.assertEqual(self.version(conn), 2)
        self.assertEqual(conn.execute('SELECT unit FROM sensors').fetchall(), [('F',)])
        self.assertEqual(utils.migrate(conn), [])
        write(self.dir, '003_more.sql', 'CREATE TABLE notes (body text);')
        self.assertEqual(utils.migrate(conn), [3])

    def test_failed_migration_changes_nothing(self):
        conn = self.base_db()
        utils.migrate(conn)
        write(self.dir, '003_broken.sql', 'CREATE TABLE notes (body text);\nINSERT INTO nope VALUES (1);')
        with self.assertRaises(sqlite3.OperationalError):
            utils.migrate(conn)
        self.assertEqual(self.version(conn), 2)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'notes'").fetchone())
        self.assertFalse(conn.in_transaction)
        conn.execute("INSERT INTO sensor_readings (sensor_id, value) VALUES (1, 1.0)")   # still writable
        conn.commit()

    def test_connection_migrates_when_opened(self):
        self.base_db().close()
        conn = utils.dbConnection()
        self.assertEqual(self.version(conn), 2)

    def test_failed_migration_on_open_alerts_and_keeps_recording(self):
        self.base_db().close()
        write(self.dir, '003_broken.sql', 'INSERT INTO nope VALUES (1);')
        with mock.patch.object(utils, 'sendAlertEmail', return_value=True) as email:
            utils.dbConnection()
        self.assertIn('Database migration failed', email.call_args[0][0][0])
        self.assertEqual(self.version(utils.dbConnection()), 2)
        temperature.addTemp('28-well', 40.0)
        self.assertEqual(utils.dbConnection().execute('SELECT count(*) FROM sensor_readings').fetchone()[0], 1)

    def test_new_database_gets_schema_then_migrations(self):
        support.reset_config(temp_sensors={'28-well': {'name': 'Well Pipe'}})
        temperature.provisionDatabase()
        conn = utils.dbConnection()
        self.assertEqual(self.version(conn), 2)
        self.assertEqual(conn.execute('SELECT name, unit FROM sensors').fetchall(), [('Well Pipe', None)])


if __name__ == '__main__':
    unittest.main()
