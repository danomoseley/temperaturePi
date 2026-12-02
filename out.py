#!/usr/bin/env python3
"""Toggle the thermostat out mode (stored in database/state.json, not config.py)."""
import utils

value = not utils.getState('thermostat_out', False)
utils.setState('thermostat_out', value)
print(value)
