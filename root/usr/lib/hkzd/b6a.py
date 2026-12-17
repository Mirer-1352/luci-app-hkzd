"""Read only the selected HK-B6A's IPv4 reports on an Ethernet interface."""

import binascii
import ctypes
import math
import socket
import struct
from base64 import b64decode


# Positions in the observed C5 record. Preserve the original HA object IDs.
SENSORS = (
    ("pm25", 5, "PM2.5", "µg/m³", "pm25"),
    ("temperature", 7, "温度", "°C", "temperature"),
    ("humidity", 8, "湿度", "%", "humidity"),
    ("co2", 9, "二氧化碳", "ppm", "carbon_dioxide"),
    ("tvoc", 10, "TVOC", "mg/m³", "volatile_organic_compounds"),
    ("formaldehyde", 11, "甲醛", "mg/m³", None),
)
REPORT_PORT = 11112
MAX_LINE = 4096


def decode_reading(line, mac):
    if len(line) > MAX_LINE or not line.startswith(b"ECHO "):
        return None
    try:
        fields = b64decode(line[5:].rstrip(b"\r"), validate=True).rstrip(b"\r\n").split(b",")
        if len(fields) != 12 or fields[0] != b"ECHO C5" or fields[3].lower() != mac:
            return None
        values = {key: float(fields[index]) for key, index, *_ in SENSORS}
    except (ValueError, binascii.Error):
        return None
    return values if all(map(math.isfinite, values.values())) else None


def selected_segment(frame, ip, mac):
    if len(frame) < 54 or frame[6:14] != mac + b"\x08\x00":
        return None
    packet = frame[14:]
    if packet[0] >> 4 != 4 or packet[9] != socket.IPPROTO_TCP:
        return None
    if ip is not None and packet[12:16] != ip:
        return None
    ip_head = (packet[0] & 15) * 4
    total, fragment = struct.unpack_from("!H2xH", packet, 2)
    if ip_head < 20 or fragment & 0x3fff or total > len(packet):
        return None
    tcp = packet[ip_head:total]
    if len(tcp) < 20:
        return None
    source, destination, sequence = struct.unpack_from("!HHI", tcp)
    tcp_head = (tcp[12] >> 4) * 4
    if destination != REPORT_PORT or tcp_head < 20 or tcp_head > len(tcp):
        return None
    syn = bool(tcp[13] & 2)
    if tcp_head == len(tcp) and not syn:
        return None
    return (source, packet[12:20]), sequence, tcp[tcp_head:], syn


class ReportStream:
    """Join consecutive TCP segments and discard duplicates or incomplete records."""

    def __init__(self):
        self.flow = None
        self.expected = 0
        self.tail = b""

    def lines(self, flow, sequence, payload, syn=False):
        if syn:
            sequence = (sequence + 1) & 0xffffffff
        if syn or flow != self.flow:
            self.flow, self.expected, self.tail = flow, sequence, b""
        delta = (sequence - self.expected + 2**31) % (2**32) - 2**31
        if delta < 0:
            payload = payload[-delta:]
            if not payload:
                return []
            sequence = self.expected
        elif delta > 0:
            self.tail = b""
        self.expected = (sequence + len(payload)) % (2**32)
        *lines, self.tail = (self.tail + payload).split(b"\n")
        if len(self.tail) > MAX_LINE:
            self.tail = b""
        return lines


class FilterProgram(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("instructions", ctypes.c_void_p)]


def attach_filter(sock, ip, mac):
    """Linux classic BPF. Reject unrelated traffic before copying it into Python."""
    # Each load is followed by a comparison jumping to the final reject on mismatch.
    checks = [
        (0x20, 6, int.from_bytes(mac[:4], "big")),  # Ethernet source, 4 + 2 bytes
        (0x28, 10, int.from_bytes(mac[4:], "big")),
        (0x30, 23, socket.IPPROTO_TCP),
    ]
    if ip is not None:
        checks.append((0x20, 26, int.from_bytes(ip, "big")))
    code = []
    for index, (load, offset, expected) in enumerate(checks):
        skip = 2 * (len(checks) - index - 1) + 4
        code.extend([(load, 0, 0, offset), (0x15, 0, skip, expected)])
    code.extend([
        (0xb1, 0, 0, 14),          # X = IPv4 header length in bytes
        (0x48, 0, 0, 16),          # TCP destination port at 14 + X + 2
        (0x15, 0, 1, REPORT_PORT),
        (0x06, 0, 0, 65535),
        (0x06, 0, 0, 0),
    ])
    buf = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *op) for op in code))
    program = FilterProgram(len(code), ctypes.addressof(buf))
    sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_ATTACH_FILTER", 26), bytes(program))


def capture_socket(interface, ip, mac):
    # Protocol zero prevents reception until the filter and interface are ready.
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    try:
        attach_filter(sock, ip, mac)
        sock.bind((interface, 0x0800))  # AF_PACKET.bind expects host byte order.
        sock.settimeout(2)
        return sock
    except Exception:
        sock.close()
        raise
