"""A write that fails because another connection holds the database must not keep it locked.

On Dec 2 2026 a slow read query made the daemon's 09:40 commit fail; the long-lived connection kept
its half-finished transaction (and the write lock), so nothing else could read the database until
the next run committed it.
"""
import os
import sqlite3
import tempfile
import unittest

from tests import support
import temperature
import utils


class DbWriteTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'sensor_values.db')
        with open(os.path.join(support.ROOT, 'sensor_values_schema.sql')) as f:
            schema = f.read()
        conn = sqlite3.connect(self.path)
        conn.executescript(schema)
        conn.execute("INSERT INTO sensors (serial_code, name) VALUES ('28-well', 'Well Pipe')")
        conn.commit()
        conn.close()
        # The daemon's connection, with a short busy timeout so the test doesn't wait 30 s.
        utils.dbConnection.conn = sqlite3.connect(self.path, timeout=0.1)
        self.addCleanup(lambda: utils.dbConnection.conn.close())

    def other(self):
        return sqlite3.connect(self.path, timeout=0.1, isolation_level=None)

    def count(self):
        conn = self.other()
        try:
            return conn.execute('SELECT count(*) FROM sensor_readings').fetchone()[0]
        finally:
            conn.close()

    def test_failed_commit_releases_the_lock(self):
        reader = self.other()
        reader.execute('BEGIN')
        reader.execute('SELECT count(*) FROM sensor_readings').fetchone()   # holds a read lock

        with self.assertRaises(sqlite3.OperationalError):
            temperature.addTemp('28-well', 40.0)
        reader.execute('COMMIT')
        reader.close()

        # Without the rollback, the daemon's connection still holds the write lock here.
        self.assertEqual(self.count(), 0)
        writer = self.other()
        writer.execute("INSERT INTO sensor_readings (sensor_id, value) VALUES (1, 1.0)")
        writer.close()

        # And the next run's write works and doesn't carry the failed row along.
        temperature.addTemp('28-well', 41.0)
        conn = self.other()
        self.assertEqual([r[0] for r in conn.execute('SELECT value FROM sensor_readings ORDER BY id')],
                         [1.0, 41.0])
        conn.close()

    def test_db_write_commits(self):
        with utils.dbWrite() as cur:
            cur.execute("INSERT INTO sensor_readings (sensor_id, value) VALUES (1, 5.0)")
        self.assertEqual(self.count(), 1)

    def test_db_write_rolls_back_on_error(self):
        with self.assertRaises(RuntimeError):
            with utils.dbWrite() as cur:
                cur.execute("INSERT INTO sensor_readings (sensor_id, value) VALUES (1, 5.0)")
                raise RuntimeError('boom')
        self.assertEqual(self.count(), 0)


class WalTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'sensor_values.db')
        self.saved = (utils.DB_PATH, utils.dbConnection.conn)
        utils.DB_PATH, utils.dbConnection.conn = self.path, None

    def tearDown(self):
        utils.dbConnection.conn.close()
        utils.DB_PATH, utils.dbConnection.conn = self.saved

    def test_connection_switches_the_file_to_wal(self):
        conn = utils.dbConnection()
        conn.execute('CREATE TABLE t (x)')
        conn.commit()
        self.assertEqual(sqlite3.connect(self.path).execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_a_long_read_does_not_block_a_write(self):
        conn = utils.dbConnection()
        conn.execute('CREATE TABLE t (x)')
        conn.commit()
        reader = sqlite3.connect(self.path, isolation_level=None)
        reader.execute('BEGIN')
        reader.execute('SELECT count(*) FROM t').fetchone()
        conn.execute('PRAGMA busy_timeout=100')
        with utils.dbWrite() as cur:          # would raise "database is locked" in rollback mode
            cur.execute('INSERT INTO t VALUES (1)')
        reader.execute('COMMIT')
        reader.close()


if __name__ == '__main__':
    unittest.main()
