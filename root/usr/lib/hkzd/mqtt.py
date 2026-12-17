"""Small synchronous MQTT 3.1.1 publisher for HA Discovery and QoS 1 readings."""

import json
import socket
import ssl
import struct

from b6a import SENSORS


def mqtt_string(value):
    encoded = value.encode("utf-8")
    return struct.pack("!H", len(encoded)) + encoded


def mqtt_packet(kind, content):
    header = bytearray([kind])
    length = len(content)
    while length >= 128:
        header.append(length % 128 | 0x80)
        length //= 128
    header.append(length)
    return header + content


class MQTTError(ConnectionError):
    """The message must be a fixed, non-sensitive status code."""


class Publisher:
    def __init__(self, config):
        self.config = config
        self.device_id = "hkzd_b6a_" + config.mac.hex()
        self.state_topic = "hkzd/b6a/" + config.mac.hex() + "/state"
        self.sock = None
        self.packet_id = 0

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def expect(self, length):
        response = bytearray()
        while len(response) < length:
            chunk = self.sock.recv(length - len(response))
            if not chunk:
                raise MQTTError("closed")
            response.extend(chunk)
        return bytes(response)

    def connect(self):
        cfg = self.config
        self.sock = socket.create_connection((cfg.host, cfg.port), timeout=5)
        if cfg.tls:
            context = ssl.create_default_context()
            self.sock = context.wrap_socket(self.sock, server_hostname=cfg.host)

        options = 0x02  # Clean session. No periodic keepalive for idle devices.
        login = mqtt_string(self.device_id)
        if cfg.username is not None:
            options |= 0xc0
            login += mqtt_string(cfg.username) + mqtt_string(cfg.password)
        content = b"\x00\x04MQTT\x04" + bytes([options]) + b"\x00\x00" + login
        self.sock.sendall(mqtt_packet(0x10, content))
        response = self.expect(4)
        if response != b"\x20\x02\x00\x00":
            if response[:3] == b"\x20\x02\x00" and response[3] in (4, 5):
                raise MQTTError("login")
            raise MQTTError("refused")

    def publish(self, topic, data, retain=False):
        self.packet_id = self.packet_id % 65535 + 1
        identifier = struct.pack("!H", self.packet_id)
        payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
        content = mqtt_string(topic) + identifier + payload
        self.sock.sendall(mqtt_packet(0x33 if retain else 0x32, content))
        if self.expect(4) != b"\x40\x02" + identifier:
            raise MQTTError("ack")

    def register_sensors(self):
        device = {
            "identifiers": [self.device_id],
            "name": self.config.name,
            "manufacturer": "海克智动",
            "model": "HK-B6A",
        }
        for key, _, name, unit, device_class in SENSORS:
            entry = {
                "name": name,
                "unique_id": f"{self.device_id}_{key}",
                "state_topic": self.state_topic,
                "value_template": "{{ value_json." + key + " }}",
                "unit_of_measurement": unit,
                "state_class": "measurement",
                "expire_after": self.config.expiry,
                "device": device,
            }
            if device_class is not None:
                entry["device_class"] = device_class
            topic = f"{self.config.prefix}/sensor/{self.device_id}/{key}/config"
            self.publish(topic, entry, retain=True)

    def send(self, reading):
        try:
            if self.sock is None:
                self.connect()
                self.register_sensors()
            self.publish(self.state_topic, reading)
        except OSError:
            self.close()
            raise
