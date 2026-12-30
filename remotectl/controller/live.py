"""Pinned LAN streams. Input packets are never replayed."""
import base64
from collections import deque
from contextlib import contextmanager
import http.client
import json
import socket
import ssl
import struct
import threading

from ..core import lan


@contextmanager
def channel(record, route, data):
    ip = record["ip"]
    der = base64.b64decode(record["der"], validate=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))
    body = json.dumps(data).encode()
    with socket.create_connection((ip, record["port"]), timeout=4,
                                  source_address=lan.source_address(record.get("source_ip"))) as raw:
        with ctx.wrap_socket(raw, server_hostname=ip) as sock:
            if sock.getpeercert(binary_form=True) != der:
                raise ValueError()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            header = (f"POST /lan/live/{route} HTTP/1.0\r\nHost: {ip}\r\n"
                      f"X-LAN-Session: {record['token']}\r\nContent-Length: {len(body)}\r\n\r\n")
            sock.sendall(header.encode("ascii") + body)
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                if response.status != 200 or response.getheader("Content-Type") != "application/x-remote-code-v1":
                    raise ValueError("stream unavailable")
                yield sock, response


def frames(response):
    while True:
        size, x, y = struct.unpack("!Iii", response.read(12))
        if not 0 < size <= 5*1024**2:
            raise ValueError()
        yield response.read(size), x, y


class Queue:
    def __init__(self):
        self.lock = threading.Condition()
        self.items = deque()
        self.closed = False

    def stop(self):
        with self.lock:
            self.closed = True
            self.items.clear()
            self.lock.notify()

    def put(self, kind, value=0, x=0, y=0):
        with self.lock:
            if self.closed:
                return
            if kind == 0:
                self.items.clear()
            if kind == 3 and self.items and self.items[-1][0] == 3:
                self.items.pop()
            if len(self.items) >= 128:
                self.stop()
                return
            self.items.append((kind, value, x, y))
            self.lock.notify()

    def pump(self, sock, response):
        sock.settimeout(1)
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.items or self.closed, .25)
                if self.closed:
                    return
                events = list(self.items) or [(7, 0, 0, 0)]
                self.items.clear()
            sock.sendall(b"".join(struct.pack("!BhHH", *event) for event in events))
            if response.read(len(events)) != b"1"*len(events):
                raise OSError("input disconnected")
