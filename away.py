#!/usr/bin/env python3
"""Toggle the thermostat away mode (stored in database/state.json, not config.py)."""
import utils

value = not utils.getState('thermostat_away', False)
utils.setState('thermostat_away', value)
print(value)
