"""Shared test setup: a fake config module and stubs for hardware/cloud libraries.

The tests must also pass on Python 3.7 (camp and quest run Raspbian buster): read mock calls as
call_args[0] / call_args[1], not .args / .kwargs (3.8+).

Import this before any project module. It replaces `config` (config.py is per-site and not in
git) with TEST_CONFIG, and stubs pyHS100 so the tests run on any machine, not just the Pi.
"""
import copy
import os
import sqlite3
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BASE_CONFIG = {
    'site_display_name': 'Test Camp',
    'temp_sensors': {
        '28-well': {'name': 'Well Pipe', 'ds_name': 'well', 'alert_threshold': 32,
                    'rrd_order': 1, 'display_order': 1},
        '28-bedroom': {'name': 'Bedroom', 'ds_name': 'bedroom', 'rrd_order': 2, 'display_order': 2},
        '28-stove': {'name': 'Woodstove', 'ds_name': 'woodstove', 'max_f': 250},
        '28-cellar': {'name': 'Cellar', 'ds_name': 'cellar', 'rrd_order': 3, 'display_order': 3},
    },
    'gmail': {'username': 'u', 'password': 'p', 'from_address': 'a', 'to_addresses': 'b',
              'site_url': 'http://example.invalid'},
}

# Project modules do `from config import config`, so they all hold this same dict object.
# reset_config() refills it in place between tests.
TEST_CONFIG = copy.deepcopy(BASE_CONFIG)

config_module = types.ModuleType('config')
config_module.config = TEST_CONFIG
sys.modules['config'] = config_module

# Runtime state (utils.getState/setState) goes to a throwaway file, never database/state.json, so
# running the tests on a live Pi can't change its buoy/alarm/thermostat flags.
import tempfile as _tempfile
import utils as _utils
_utils.STATE_PATH = os.path.join(_tempfile.mkdtemp(prefix='temperaturePi-tests-'), 'state.json')

if 'pyHS100' not in sys.modules:
    sys.modules['pyHS100'] = types.SimpleNamespace(SmartPlug=None)


def reset_state():
    try:
        os.remove(_utils.STATE_PATH)
    except FileNotFoundError:
        pass


def reset_config(**overrides):
    reset_state()
    TEST_CONFIG.clear()
    TEST_CONFIG.update(copy.deepcopy(BASE_CONFIG))
    TEST_CONFIG.update(overrides)
    return TEST_CONFIG


def fresh_db():
    """Point utils.dbConnection at an in-memory database with the real schema."""
    import utils
    conn = sqlite3.connect(':memory:')
    with open(os.path.join(ROOT, 'sensor_values_schema.sql')) as f:
        conn.executescript(f.read())
    utils.dbConnection.conn = conn
    return conn


def write_probe(w1_dir, serial, temp_f=None, crc='YES', raw=None):
    """Create or update a fake /sys/bus/w1/devices/<serial>/w1_slave file."""
    d = os.path.join(w1_dir, serial)
    os.makedirs(d, exist_ok=True)
    if raw is None:
        raw = round((temp_f - 32) * 5 / 9 * 1000)
    with open(os.path.join(d, 'w1_slave'), 'w') as f:
        f.write('72 01 4b 46 7f ff 0e 10 57 : crc=57 %s\n' % crc)
        f.write('72 01 4b 46 7f ff 0e 10 57 t=%d\n' % raw)


def remove_probe(w1_dir, serial):
    import shutil
    shutil.rmtree(os.path.join(w1_dir, serial))
