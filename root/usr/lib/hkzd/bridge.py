"""Managed HKZD service. Credentials are read locally, never passed as arguments."""

import json
import os
import queue
import re
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time

from b6a import ReportStream, capture_socket, decode_reading, selected_segment
from mqtt import MQTTError, Publisher


STATUS_DIR = "/tmp/run/hkzd"
RETRY_DELAY = 10


class Config:
    def __init__(self, values):
        def text(key, default="", limit=128):
            value = values.get(key, default)
            if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
                raise ValueError(key)
            return value

        def number(key, default, lo, hi):
            value = text(key, str(default))
            if not value.isascii() or not value.isdigit() or not lo <= int(value) <= hi:
                raise ValueError(key)
            return int(value)

        self.interface = text("interface")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", self.interface) or self.interface in (".", "..", "lo"):
            raise ValueError("interface")
        raw = text("device_mac")
        if not re.fullmatch(r"[0-9a-f]{2}([:-]?)[0-9a-f]{2}(?:\1[0-9a-f]{2}){4}", raw, re.I):
            raise ValueError("device_mac")
        self.mac = bytes.fromhex(raw.replace(":", "").replace("-", ""))
        if not any(self.mac) or self.mac[0] & 1:
            raise ValueError("device_mac")
        ip = text("device_ip")
        self.ip = socket.inet_pton(socket.AF_INET, ip) if ip else None
        self.name = text("name") or "海克智动 HK-B6A"
        self.host = text("mqtt_host", limit=253)
        if ":" in self.host:
            socket.inet_pton(socket.AF_INET6, self.host)
        elif not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", self.host):
            raise ValueError("mqtt_host")
        self.port = number("mqtt_port", 1883, 1, 65535)
        self.tls = bool(number("tls", 0, 0, 1))
        self.username = self.password = None
        if number("auth", 1, 0, 1):
            self.username = text("mqtt_user")
            self.password = text("mqtt_password", limit=512)
            if not self.username or not self.password:
                raise ValueError("auth")
        self.prefix = text("discovery_prefix", "homeassistant")
        if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", self.prefix, re.ASCII):
            raise ValueError("discovery_prefix")
        self.expiry = number("expire_after", 180, 10, 86400)


def load_config():
    # rpcd returns JSON, including literal quotes and spaces in the password.
    raw = subprocess.check_output(
        ["/bin/ubus", "call", "uci", "get", '{"config":"hkzd","section":"main"}'],
        timeout=10, stderr=subprocess.DEVNULL,
    )
    values = json.loads(raw)["values"]
    if not isinstance(values, dict) or values.get("enabled") != "1":
        raise ValueError("enabled")
    return Config(values)


class Status:
    """Atomically expose only operational details in RAM, never the UCI options."""

    def __init__(self, directory=STATUS_DIR):
        self.directory = directory
        self.lock = threading.Lock()
        self.data = {"pid": os.getpid()}
        self.warned = False

    def update(self, **fields):
        with self.lock:
            self.data.update(fields)
            try:
                os.makedirs(self.directory, mode=0o700, exist_ok=True)
                info = os.lstat(self.directory)
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077):
                    raise PermissionError()
                path = os.path.join(self.directory, "status.json")
                with open(path + ".new", "w", encoding="utf-8") as output:
                    json.dump(self.data, output, allow_nan=False)
                os.replace(path + ".new", path)
                self.warned = False
            except OSError:
                if not self.warned:
                    print("hkzd: unable to write runtime status", file=sys.stderr, flush=True)
                    self.warned = True


def mqtt_error(error):
    if isinstance(error, MQTTError):
        return str(error)
    if isinstance(error, ssl.SSLCertVerificationError):
        return "certificate"
    if isinstance(error, ssl.SSLError):
        return "tls"
    if isinstance(error, socket.gaierror):
        return "dns"
    return "network"


class Forwarder:
    """Keep only the freshest sample while the broker is slow or unreachable."""

    def __init__(self, publisher, status):
        self.publisher = publisher
        self.status = status
        self.pending = queue.Queue(maxsize=1)
        self.retry_at = 0

    def submit(self, reading):
        now = time.monotonic()
        self.status.update(last_read=now, reading=reading)
        if now < self.retry_at:
            return
        try:
            self.pending.get_nowait()
        except queue.Empty:
            pass
        self.pending.put_nowait((now, reading))

    def send_next(self):
        timestamp, reading = self.pending.get()
        if timestamp < self.retry_at or time.monotonic() - timestamp >= self.publisher.config.expiry:
            return
        try:
            self.publisher.send(reading)
            self.status.update(last_sent=time.monotonic(), mqtt_error=None)
        except OSError as error:
            self.retry_at = time.monotonic() + RETRY_DELAY
            reason = mqtt_error(error)
            self.status.update(mqtt_error=reason)
            print(f"hkzd: MQTT {reason}, retrying on a fresh reading", file=sys.stderr, flush=True)

    def run(self):
        while True:
            self.send_next()


def monitor(config, status, forwarder, worker):
    mac_text = config.mac.hex().encode("ascii")
    while True:
        try:
            index = socket.if_nametoindex(config.interface)
            with capture_socket(config.interface, config.ip, config.mac) as sock:
                stream = ReportStream()
                status.update(capturing=True)
                while worker.is_alive():
                    try:
                        frame = sock.recv(65535)
                    except socket.timeout:
                        if socket.if_nametoindex(config.interface) != index:
                            break
                        continue
                    segment = selected_segment(frame, config.ip, config.mac)
                    if segment is None:
                        continue
                    for line in stream.lines(*segment):
                        reading = decode_reading(line, mac_text)
                        if reading is not None:
                            forwarder.submit(reading)
                if not worker.is_alive():
                    raise RuntimeError("publisher stopped")
        except OSError as error:
            status.update(capturing=False)
            print(f"hkzd: capture unavailable (errno {error.errno}), retrying",
                  file=sys.stderr, flush=True)
            time.sleep(RETRY_DELAY)


def main():
    os.umask(0o077)
    status = Status()
    while True:
        try:
            config = load_config()
            break
        except (KeyError, ValueError, OSError, subprocess.SubprocessError):
            status.update(config_error=True)
            print("hkzd: check UCI configuration and rpcd", file=sys.stderr, flush=True)
            time.sleep(30)
    status.update(config_error=False, expiry=config.expiry)
    forwarder = Forwarder(Publisher(config), status)
    worker = threading.Thread(target=forwarder.run, daemon=True)
    worker.start()
    monitor(config, status, forwarder, worker)


if __name__ == "__main__":
    main()
