config = {
    # Shown in the page title and alerts; also names the MQTT topics (temperaturePi/red_camp/...).
    'site_display_name': 'Red Camp',
    'temp_sensors': {
        '28-00043c93b0ff': {
            'name': 'Living Room',
            'disabled': True,
            'ds_name': 'living_room',
            'alert_threshold': 40,
            'display_order': 1,
            'rrd_order': 5,
            'color': '#66CCFF',
            'thermostat_enabled': False,
            'thermostat_target': 50,
            'thermostat_temp_variance': 5,
            'heat_smart_plug_ip': '192.168.1.121'
        },
        '28-00043c939cff': {
            'name': 'Bedroom',
            'ds_name': 'bedroom',
            'alert_threshold': 40,
            'display_order': 2,
            'rrd_order': 1,
            'color': '#0033CC'
        },
        '28-00044a37deff': {
            'name': 'Kitchen Sink',
            'ds_name': 'kitchen_sink',
            'alert_threshold': 40,
            'display_order': 3,
            'rrd_order': 6,
            'color': '#fdd80e'
        },
        '28-00043c93b8ff': {
            'name': 'Cellar',
            'ds_name': 'north_cellar',
            'alert_threshold': 40,
            'display_order': 4,
            'rrd_order': 3,
            'color': '#CC00CC'
        },
        '28-00043c92ddff': {
            'name': 'Well Pipe',
            'ds_name': 'under_stairs',
            'alert_threshold': 40,
            'display_order': 5,
            'rrd_order': 2,
            'color': '#009900'
        },
        '28-00043b6f76ff': {
            'name': 'Outside',
            'ds_name': 'outside',
            'display_order': 6,
            'rrd_order': 4,
            'color': '#CC0000'
        },
        # A hot probe: no rrd_order, so it is saved to sensor_values.db and sent over MQTT but
        # kept off temp.rrd and the temperature graph. max_f raises the default 120 F limit
        # (min_f, default -100, works the same way).
        '28-01131b80cb5f': {
            'name': 'Woodstove',
            'ds_name': 'woodstove',
            'max_f': 250
        }
    },
    # Alert emails: each problem is emailed once, repeated every alert_repeat_hours while it lasts,
    # and a "Recovered" email is sent when it clears. A below-threshold alert clears only once the
    # temperature is alert_hysteresis degrees above the threshold.
    'alert_repeat_hours': 4,
    'alert_hysteresis': 1.0,
    'humidity_sensors': {
        14: {
            'name': 'Living Room',
            'ds_name': 'living_room',
            'display_order': 1,
            'rrd_order': 1,
            'color': '#66CCFF'
        }
    },
    'pressure_sensors': {
        77: {
            'name': 'Air Pressure',
            'ds_name': 'pressure',
            'display_order': 1,
            'rrd_order': 1,
            'color': '#66CCFF'
        }
    },
    'radon_sensors': {
        1234567890 : {
            'name': 'Basement',
            'ds_name': 'basement',
            'display_order': 1,
            'rrd_order': 1,
            'color': '#66CCFF'
        }
    },
    'radon_sensors_disabled': False,
    'lake_temp_sensors_disabled': False,
    'lake_temp_sensors': {
        'air_temperature': {
            'name': 'Air',
            'ds_name': 'temp_air',
            'display_order': 1,
            'rrd_order': 1,
            'color': '#f5d831'
        },
        'temp_0m': {
            'name': 'Surface',
            'ds_name': 'temp_0m',
            'display_order': 2,
            'rrd_order': 2,
            'color': '#66CCFF'
        },
        'temp_2m': {
            'name': '2 Meters',
            'ds_name': 'temp_2m',
            'display_order': 3,
            'rrd_order': 3,
            'color': '#5CBEFA'
        },
        'temp_4m': {
            'name': '4 Meters',
            'ds_name': 'temp_4m',
            'display_order': 4,
            'rrd_order': 4,
            'color': '#53B0F5'
        },
        'temp_10m': {
            'name': '10 Meters',
            'ds_name': 'temp_10m',
            'display_order': 5,
            'rrd_order': 5,
            'color': '#4AA2F1'
        },
        'temp_14m': {
            'name': '14 Meters',
            'ds_name': 'temp_14m',
            'display_order': 6,
            'rrd_order': 6,
            'color': '#4094EC'
        },
        'temp_20m': {
            'name': '20 Meters',
            'ds_name': 'temp_20m',
            'display_order': 7,
            'rrd_order': 7,
            'color': '#3786E7'
        },
        'temp_25m': {
            'name': '25 Meters',
            'ds_name': 'temp_25m',
            'display_order': 8,
            'rrd_order': 8,
            'color': '#2E78E3'
        },
        'temp_30m': {
            'name': '30 Meters',
            'ds_name': 'temp_30m',
            'display_order': 9,
            'rrd_order': 9,
            'color': '#256ADE'
        },
        'temp_35m': {
            'name': '35 Meters',
            'ds_name': 'temp_35m',
            'display_order': 10,
            'rrd_order': 10,
            'color': '#1B5CD9'
        },
        'temp_40m': {
            'name': '40 Meters',
            'ds_name': 'temp_40m',
            'display_order': 11,
            'rrd_order': 11,
            'color': '#124ED5'
        },
        'temp_44m': {
            'name': '44 Meters',
            'ds_name': 'temp_44m',
            'display_order': 12,
            'rrd_order': 12,
            'color': '#0940D0'
        },
        'temp_48m': {
            'name': '48 Meters',
            'ds_name': 'temp_48m',
            'display_order': 13,
            'rrd_order': 13,
            'color': '#0033CC'
        }
    },
    'wind_speed_sensors': {
        'windsp': {
            'color': '#53B0F5',
            'display_order': 1,
            'ds_name': 'lake_wind_speed',
            'name': 'Lake Wind Speed',
            'rrd_order': 1
        },
        'max_windsp': {
            'color': '#66CCFF',
            'display_order': 2,
            'ds_name': 'max_lake_wind_speed',
            'name': 'Max Lake Wind Speed',
            'rrd_order': 2
        }
    },
    # Alerts (low temperatures, failing backups, the lake is calm...) go to every channel set here:
    # ntfy, email, or both. Without either they're only written to the journal.
    # ntfy: a push notification to the ntfy app; url = server + topic (keep the topic secret, anyone
    # who knows it can read and send). 'token' is only for a server that needs an access token.
    'ntfy': {
        'url': 'https://ntfy.sh/my-secret-topic',
    },
    'gmail': {
        'username': 'email@gmail.com',
        'password': 'password',
        'from_address': 'email@gmail.com',
        'to_addresses': 'email@gmail.com',
        'site_url': 'http://my.awesometemp.com'
    },
    's3': 's3://my.domain.com/camp',
    's3_bucket': 'my.domain.com',
    # Fast MQTT readings from temperaturepi_daemon.py, published to
    # temperaturePi/<site>/sensors_high_resolution when they change (and every heartbeat_seconds).
    # Probes here don't need to be in temp_sensors. A failed read leaves the key out, or sends null
    # with null_on_error.
    # MQTT broker for live readings (e.g. Home Assistant); needs paho-mqtt (requirements-optional.txt).
    # Leave it out if nothing listens.
    'mqtt': {'host': '192.168.1.3'},
    'high_resolution': {
        'interval_seconds': 10,
        'heartbeat_seconds': 300,
        'sensors': [
            {'serial': '28-01144d2d81aa', 'key': 'basement_heater'},
            {'serial': '28-01131b80cb5f', 'key': 'woodstove', 'null_on_error': True},
        ],
    },
    # Backups of database/ and config.py (backup_db.py, run hourly by the daemon). The server needs
    # this Pi's ssh key, plus sqlite3 and rsync.
    'remote': {'host': '192.168.1.2', 'user': 'temperaturePi', 'path': '/backups/mysite/'},
    # Optional; these are the defaults. A snapshot is a full copy (~25 min on a Pi 1 for 1 GB), taken
    # right away if the server copy is missing or damaged, and at snapshot_hour if the schema was
    # changed by hand (not through migrations/); snapshot_weekday (0 = Monday ... 6 = Sunday) adds a
    # weekly one.
    'backup': {'minute': 17, 'snapshot_weekday': None, 'snapshot_hour': 4, 'bwlimit_kbps': 2000,
               'alert_after_failures': 3},
    # Folder in the bucket when several sites share one, e.g. 'quest/'. Default: bucket root.
    's3_prefix': '',
    # PNG graphs: True = all (default), False = none, or a list to keep, e.g. for a phone widget.
    # Names are <chart>_<daily|weekly|monthly|yearly>[_mobile].png. Drawn by pngchart.py with Pillow
    # (pip install Pillow) from the same data as the page; without Pillow, rrdtool draws them.
    # The page from deploy_site.py draws its charts in the browser from data/*.json instead.
    'png_graphs': ['temp_daily.png', 'temp_daily_mobile.png'],
    # Charts this site shows from another site's data instead of reading the sensors itself, as
    # {chart id: that site's data/ URL}. E.g. a neighbouring camp showing Red Camp's lake chart,
    # so only one Pi reads the lake buoy (leave its lake_temp_sensors out or disabled). The other
    # site must send an Access-Control-Allow-Origin header for its data/ files.
    #'linked_charts': {'lake_temp': 'https://redcamp.my.domain.com/data/'},
    # The browser-chart page (site/index.html), filled in and uploaded by deploy_site.py.
    # Every key is optional; see deploy_site.py.
    'site': {
        'title': 'Red Camp Temperature',
        'description': 'Live photo, current day timelapse, and historical temperatures at Red Camp.',
        'url': 'https://my.domain.com',
        'image': 'https://my.domain.com/latest_pic.jpg',
        'timezone': 'America/New_York',
        'header_html': """
    <div class="links">
      <a href="latest_pic.jpg">Current Photo</a> &nbsp;|&nbsp; <a href="https://timelapse.my.domain.com">Today's Timelapse</a>
    </div>
    <div class="media" style="padding-top: 75.12%">
      <iframe src="https://timelapse.my.domain.com/clip" allow="autoplay; picture-in-picture" allowfullscreen></iframe>
    </div>""",
    },
}
