-- Red camp's database had two indexes on id. id is the table's row id, which SQLite indexes already,
-- so they only cost space (about 200 MB of its 1 GB file) and a little time on every insert. The
-- freed pages are reused by new readings; the file itself doesn't shrink without a VACUUM.
-- No index on timestamp is added (Dec 2026): it would grow camp's file by ~70% for queries the code
-- doesn't make in normal running. Run ad-hoc time-range queries on the backup copy on media.home,
-- never on a Pi's live database.
DROP INDEX IF EXISTS idx_sensor_readings_id_timestamp;
DROP INDEX IF EXISTS idx_sensor_readings_id;
