# Database migrations

Every change to the schema of `database/sensor_values.db` goes here as a numbered SQL file, so it
reaches every site's database (and its backup copy) when that site pulls the code:

    migrations/001_drop_redundant_id_indexes.sql
    migrations/002_add_sensor_units.sql

- The daemon applies new migrations when it opens the database (on start: restart it after
  `git pull`) and records the last one in `PRAGMA user_version`. Version 0 is
  `sensor_values_schema.sql` as it was before migrations existed; new installs run that file, then
  every migration.
- Each file runs in one transaction, so a failing migration changes nothing. Don't put `BEGIN` or
  `COMMIT` in the file. A failure is logged and emailed, and readings keep being recorded.
- The backup replays the same files on the server's copy, so they must give the same result
  anywhere: no `now()`, `random()` or anything else that differs between two runs.
- Never edit or renumber a migration that has been pushed; add a new one.
- Changing the schema by hand instead makes the backup take a full snapshot of the database at
  04:17 (~25 minutes on a Pi 1).

Check a database's version: `sqlite3 database/sensor_values.db "PRAGMA user_version"`
