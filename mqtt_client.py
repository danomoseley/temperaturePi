"""A persistent MQTT connection for the daemon (paho-mqtt), with an online/offline status topic.

The broker publishes 'offline' (retained) on temperaturePi/<site>/status if the Pi drops off without
saying goodbye, so Home Assistant can mark its sensors unavailable within about a keepalive period
instead of waiting for expire_after.
"""
import paho.mqtt.client as mqtt


class MqttConnection:
    def __init__(self, host, site_slug, port=1883, keepalive=60):
        self.status_topic = 'temperaturePi/%s/status' % site_slug
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='temperaturePi-%s' % site_slug)
        self.client.will_set(self.status_topic, 'offline', qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.reconnect_delay_set(min_delay=1, max_delay=60)
        # connect_async + loop_start: connects (and reconnects) in paho's background thread, so a
        # broker that's down at boot doesn't stop the sensors from being read and logged.
        self.client.connect_async(host, port, keepalive=keepalive)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if not reason_code.is_failure:
            client.publish(self.status_topic, 'online', qos=1, retain=True)

    def publish(self, topic, payload, retain=True):
        """Publish (retained by default, so HA has a value right after it restarts).
        Returns False if not connected; the message is dropped, the next one will go out."""
        if not self.client.is_connected():
            return False
        return self.client.publish(topic, payload, qos=0, retain=retain).rc == mqtt.MQTT_ERR_SUCCESS

    def close(self):
        """Clean shutdown: say 'offline' ourselves (the will is only sent on an unexpected drop)."""
        try:
            if self.client.is_connected():
                self.client.publish(self.status_topic, 'offline', qos=1, retain=True).wait_for_publish(5)
        finally:
            self.client.disconnect()
            self.client.loop_stop()
