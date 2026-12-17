"""Synthetic records only. No sensor, LAN, MQTT login or router is required."""

import base64
import contextlib
import io
import json
import os
import secrets
import socket
import ssl
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "root/usr/lib/hkzd"))
import b6a
import bridge
import mqtt


MAC = bytes([2, 0, 0, 0, 0, 1])
IP = socket.inet_aton("192.0.2.10")
SAMPLE = dict(pm25=12.0, temperature=23.5, humidity=61.0, co2=706.0, tvoc=0.12, formaldehyde=0.019)


def options(**overrides):
    v = dict(interface="br-lan", device_mac=MAC.hex(), device_ip=socket.inet_ntoa(IP),
             mqtt_host="broker.invalid", mqtt_user="test", mqtt_password=secrets.token_hex())
    return {**v, **overrides}


def record(mac=MAC, pm="12", kind="C5"):
    raw = f"ECHO {kind},a,b,{mac.hex().upper()},c,{pm},d,23.5,61,706,0.12,0.019\r\n"
    return b"ECHO " + base64.b64encode(raw.encode()) + b"\r\n"


def frame(data, seq=1, source=MAC, ip=IP, port=11112, frag=0, tcp_options=b"", ip_options=b""):
    ethernet = bytes(6) + source + b"\x08\x00"
    tcp = struct.pack("!HHIIBBHHH", 30000, port, seq, 0,
                      (5 + len(tcp_options) // 4) << 4, 0x18, 1000, 0, 0) + tcp_options
    total = 20 + len(ip_options) + len(tcp) + len(data)
    ipv4 = struct.pack("!BBHHHBBH4s4s", 0x45 + len(ip_options) // 4, 0, total, 1, frag,
                       64, 6, 0, ip, socket.inet_aton("192.0.2.20")) + ip_options
    return ethernet + ipv4 + tcp + data


class ProtocolTests(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(b6a.decode_reading(record().rstrip(b"\n"), MAC.hex().encode()), SAMPLE)

    def test_invalid_records(self):
        for line in (b"PING", b"ECHO %", b"ECHO QQ==", record(bytes(6)), record(pm="NaN"),
                     record(pm="-inf"), record(pm="1e1000"), record(pm="1,2"),
                     record(kind="C4"), b"x" * 4097):
            self.assertIsNone(b6a.decode_reading(line.rstrip(b"\n"), MAC.hex().encode()))

    def test_filters_and_headers(self):
        for packet in (frame(b""), frame(b"ab", source=bytes(6)), frame(b"ab", ip=bytes(4)),
                       frame(b"a", port=11113), frame(b"a", frag=0x2000), frame(b"ab")[:-1]):
            self.assertIsNone(b6a.selected_segment(packet, IP, MAC))
        packet = frame(record(), ip_options=bytes(4), tcp_options=bytes(8))
        for length in range(len(packet)):
            self.assertIsNone(b6a.selected_segment(packet[:length], IP, MAC))
        self.assertEqual(b6a.selected_segment(packet, IP, MAC)[2], record())
        self.assertEqual(b6a.selected_segment(frame(record(), ip=bytes(4)), None, MAC)[2], record())

    def test_malformed_header_lengths(self):
        for index, value in [(14, 0x65), (14, 0x44), (23, 17), (46, 0x40), (46, 0xf0)]:
            pkt = bytearray(frame(b"x"))
            pkt[index] = value
            self.assertIsNone(b6a.selected_segment(pkt, IP, MAC))

    def test_split_duplicate_overlap_and_wrap(self):
        stream = b6a.ReportStream()
        line = record()
        start = 2**32 - 10
        for _ in range(2):
            self.assertEqual(stream.lines(*b6a.selected_segment(frame(line[:18], start), IP, MAC)), [])
        parts = stream.lines(*b6a.selected_segment(frame(line[14:] + line, 4), IP, MAC))
        self.assertEqual(parts, [line[:-1], line[:-1]])

    def test_gaps_flows_and_new_syn(self):
        s = b6a.ReportStream()
        s.lines(1, 1, b"abc")
        self.assertEqual(s.lines(1, 5, b"de\nf"), [b"de"])
        self.assertEqual(s.lines(2, 9, b"g\nh"), [b"g"])
        self.assertEqual(s.lines(2, 1, b"", True), [])
        self.assertEqual(s.lines(2, 2, b"i\n"), [b"i"])
        s.lines(3, 0, b"x" * 5000)
        self.assertFalse(s.tail)

    @unittest.skipUnless(sys.platform.startswith("linux"), "classic Linux BPF")
    def test_kernel_filter(self):
        for ip in (IP, None):
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            with a, b:
                b6a.attach_filter(b, ip, MAC)
                b.settimeout(1)
                a.send(frame(b"wrong mac", source=bytes(6)))
                a.send(frame(b"wrong port", port=2222))
                if ip:
                    a.send(frame(b"wrong IP", ip=bytes(4)))
                good = frame(record(), ip=ip or bytes(4), ip_options=bytes(4))
                a.send(good)
                self.assertEqual(b.recv(4096), good)


class ConfigTests(unittest.TestCase):
    def test_require_valid_input(self):
        for key, bad in {
            "device_mac": ["11", "000000000000", "ff" * 6, "02-00:00000001"],
            "interface": ["", "lo", "../lan", "br-lan;sh", "a" * 16],
            "device_ip": ["abc", "192.0.2.1/24"],
            "mqtt_host": ["", "mqtt://example.org", "x/host", "test:1883"],
            "mqtt_port": ["0", "65536", "-1", "1.5"],
            "mqtt_user": [""], "mqtt_password": ["", "a\nb", "x" * 513],
            "tls": ["on"], "auth": ["2"], "expire_after": ["9", "86401"],
            "discovery_prefix": ["", "ha/#", "+", "/ha", "ha//b", "ha/"],
        }.items():
            for value in bad:
                with self.subTest(key=key, value=value):
                    with self.assertRaises((ValueError, OSError)):
                        bridge.Config(options(**{key: value}))

    def test_anonymous_dhcp_and_mac_forms(self):
        for sep in (":", "-", ""):
            cfg = bridge.Config(options(auth="0", device_ip="", mqtt_host="::1",
                                        device_mac=sep.join("%02X" % b for b in MAC)))
            self.assertEqual(cfg.mac, MAC)
            self.assertIsNone(cfg.ip)
            self.assertIsNone(cfg.username)
            self.assertIsNone(cfg.password)

    def test_local_config_never_passed_on_command_line(self):
        password = secrets.token_hex() + " !'\"$() 空格 "
        raw = json.dumps({"values": options(enabled="1", mqtt_password=password)}).encode()
        with patch("subprocess.check_output", return_value=raw) as read:
            self.assertEqual(bridge.load_config().password, password)
            self.assertNotIn(password, str(read.call_args))
            self.assertFalse(read.call_args[1].get("shell"))

    def test_disabled_default_and_narrow_acl(self):
        config = (ROOT / "root/etc/config/hkzd").read_text()
        self.assertIn("option enabled '0'", config)
        for field in ["device_mac", "device_ip", "mqtt_user", "mqtt_password", "mqtt_host"]:
            self.assertNotIn(field, config)
        for path in (ROOT / "root/usr/share").rglob("*.json"):
            json.loads(path.read_text(encoding="utf-8"))
        acl = json.loads((ROOT / "root/usr/share/rpcd/acl.d/luci-app-hkzd.json").read_text())
        scope = acl["luci-app-hkzd"]
        self.assertEqual(scope["write"], {"uci": ["hkzd"]})
        self.assertEqual(scope["read"]["file"], {bridge.STATUS_DIR + "/status.json": ["read"]})

    @unittest.skipIf(os.name != "posix", "POSIX runtime directory")
    def test_status_is_private(self):
        with tempfile.TemporaryDirectory() as path:
            s = bridge.Status(path)
            s.update(last_read=12, reading=SAMPLE)
            s.update(last_sent=13)
            data = json.loads((Path(path) / "status.json").read_text())
            self.assertEqual(data["reading"], SAMPLE)
            self.assertEqual(data["last_sent"], 13)
            self.assertEqual(len(os.listdir(path)), 1)


class FakeBroker:
    """Verify outgoing wire data, returning deliberately fragmented acknowledgements."""

    def __init__(self, connack=0, bad_ack=False):
        self.connack = connack
        self.bad_ack = bad_ack
        self.pending = bytearray()
        self.messages = []
        self.closed = False

    def sendall(self, packet):
        packet = bytes(packet)
        pos = 1
        length = 0
        while True:
            val = packet[pos]
            length += (val & 127) << (7 * (pos - 1))
            pos += 1
            if val < 128:
                break
        body = packet[pos:]
        assert length == len(body)
        if packet[0] == 0x10:
            self.login = body
            self.pending += bytes([0x20, 2, 0, self.connack])
        else:
            end = 2 + int.from_bytes(body[:2], "big")
            self.messages.append((packet[0], body[2:end].decode(), json.loads(body[end+2:])))
            self.pending += b"\x40\x02" + (b"\0\0" if self.bad_ack else body[end:end+2])

    def recv(self, size):
        byte = self.pending[:1]
        del self.pending[:1]
        return byte

    def close(self):
        self.closed = True


class PublishingTests(unittest.TestCase):
    def test_discovery_and_data(self):
        cfg = bridge.Config(options())
        pub = mqtt.Publisher(cfg)
        broker = FakeBroker()
        with patch("socket.create_connection", return_value=broker):
            pub.send(SAMPLE)
            pub.send(SAMPLE)
        self.assertIn(mqtt.mqtt_string(cfg.password), broker.login)
        self.assertEqual(broker.login[7], 0xc2)
        expected_id = "hkzd_b6a_" + MAC.hex()
        state = "hkzd/b6a/" + MAC.hex() + "/state"
        self.assertEqual(len(broker.messages), 8)
        for key, (kind, topic, payload) in zip(SAMPLE, broker.messages):
            self.assertEqual(kind, 0x33)
            self.assertEqual(topic, f"homeassistant/sensor/{expected_id}/{key}/config")
            self.assertEqual(payload["device"]["identifiers"], [expected_id])
            self.assertEqual(payload["unique_id"], f"{expected_id}_{key}")
            self.assertEqual(payload["state_topic"], state)
            self.assertEqual(payload["expire_after"], 180)
        self.assertEqual(broker.messages[6:], [(0x32, state, SAMPLE)] * 2)
        self.assertNotIn(cfg.password, str(broker.messages))

    def test_login_and_ack_rejection_force_rediscovery(self):
        cfg = bridge.Config(options(auth="0", discovery_prefix="local/ha", expire_after="30"))
        pub = mqtt.Publisher(cfg)
        bad_login, bad_ack, good = FakeBroker(5), FakeBroker(bad_ack=True), FakeBroker()
        with patch("socket.create_connection", side_effect=[bad_login, bad_ack, good]):
            for code in ("login", "ack"):
                with self.assertRaisesRegex(mqtt.MQTTError, code):
                    pub.send(SAMPLE)
                self.assertIsNone(pub.sock)
            pub.send(SAMPLE)
        self.assertTrue(bad_login.closed and bad_ack.closed)
        self.assertEqual(len(good.messages), 7)
        self.assertEqual(good.login[7], 2)
        self.assertTrue(good.messages[0][1].startswith("local/ha/"))
        self.assertEqual(good.messages[0][2]["expire_after"], 30)

    def test_tls_checks_hostname(self):
        cfg = bridge.Config(options(tls="1"))
        with patch("socket.create_connection") as connect, patch("ssl.create_default_context") as context:
            context.return_value.wrap_socket.return_value = FakeBroker()
            mqtt.Publisher(cfg).send(SAMPLE)
            context.return_value.wrap_socket.assert_called_once_with(connect.return_value, server_hostname=cfg.host)
        self.assertEqual(bridge.mqtt_error(ssl.SSLCertVerificationError()), "certificate")

    def test_retry_discards_old_readings_without_exposing_errors(self):
        pub, status = Mock(), Mock()
        pub.config = bridge.Config(options())
        fwd = bridge.Forwarder(pub, status)
        pub.send.side_effect = [OSError(pub.config.password), None]
        fwd.submit(SAMPLE)
        fwd.submit({"co2": 650})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            fwd.send_next()
        self.assertNotIn(pub.config.password, err.getvalue())
        self.assertNotIn(pub.config.password, str(status.mock_calls))
        pub.send.assert_called_once_with({"co2": 650})
        fwd.submit(SAMPLE)
        self.assertTrue(fwd.pending.empty())
        with patch("time.monotonic", return_value=time.monotonic() + 11):
            fwd.submit({"co2": 651})
            fwd.send_next()
        pub.send.assert_called_with({"co2": 651})

    def test_expired_queue(self):
        pub = Mock()
        pub.config = bridge.Config(options())
        fwd = bridge.Forwarder(pub, Mock())
        fwd.submit(SAMPLE)
        with patch("time.monotonic", return_value=time.monotonic() + 181):
            fwd.send_next()
        pub.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
