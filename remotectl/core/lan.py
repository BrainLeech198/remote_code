"""Private LAN transport and per-user protected records."""

import ctypes
from ctypes import wintypes
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import tempfile
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from datetime import datetime, timedelta, timezone

_PRIVATE = tuple(ipaddress.ip_network(n) for n in
                 ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def private_ip(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in network for network in _PRIVATE):
        raise ValueError("请选择私网 IPv4 地址")
    return str(address)


def interfaces():
    import psutil
    found = []
    for name, addresses in psutil.net_if_addrs().items():
        for address in addresses:
            try:
                found.append((name, private_ip(address.address)))
            except ValueError:
                pass
    return sorted(set(found))


def fingerprint(der):
    return hashlib.sha256(der).hexdigest().upper()


def certificate(ip):
    ip = ipaddress.IPv4Address(ip)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "RemoteCtl LAN")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=8))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.DER),
            key.private_bytes(serialization.Encoding.PEM,
                              serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


def server_context(der, key):
    # OpenSSL requires filenames. Files exist only while loading the context.
    with tempfile.TemporaryDirectory(prefix="remotectl-lan-") as folder:
        cert_path, key_path = Path(folder, "cert.pem"), Path(folder, "key.pem")
        cert_path.write_text(ssl.DER_cert_to_PEM_cert(der), encoding="ascii")
        key_path.write_bytes(key)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_path, key_path)
    return context


def source_address(source_ip):
    return (private_ip(source_ip), 0) if source_ip is not None else None


def candidate_certificate(ip, port, source_ip=None):
    # This initial handshake sends no HTTP or application data.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((ip, port), timeout=5, source_address=source_address(source_ip)) as sock:
        with context.wrap_socket(sock, server_hostname=ip) as tls:
            return tls.getpeercert(binary_form=True)


def request(ip, port, der, path, payload=None, token=None, timeout=5, deadline=None, source_ip=None):
    # Trust only the locally confirmed certificate. Verify IP SAN and dates
    # during the handshake, then compare the exact certificate before HTTP.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))
    conn = http.client.HTTPSConnection(ip, port, context=context, timeout=timeout)
    try:
        if deadline is None:
            # Pairing uses literal addresses. A slow command must not extend the
            # TCP or handshake budget. The operation timeout covers first byte.
            sock = socket.create_connection((ip, port), timeout=min(timeout, 5),
                                            source_address=source_address(source_ip))
            try:
                sock.settimeout(min(timeout, 8))
                conn.sock = context.wrap_socket(sock, server_hostname=ip)
                conn.sock.settimeout(timeout)
            except BaseException:
                sock.close()
                raise
        else:
            sock = deadline.connect((ip, port), source_address=source_address(source_ip))
            try:
                conn.sock = context.wrap_socket(sock, server_hostname=ip,
                                                do_handshake_on_connect=False)
                deadline.attach(conn.sock)
                conn.sock.settimeout(deadline.remaining())
                conn.sock.do_handshake()
            except BaseException:
                sock.close()
                raise
        if fingerprint(conn.sock.getpeercert(binary_form=True)) != fingerprint(der):
            raise ValueError("证书已变化，请重新核对")
        binary = path == "/lan/transfer"
        body = payload if binary else json.dumps(payload or {}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if binary:
            headers["Content-Type"] = "application/octet-stream"
        if token:
            headers["X-LAN-Session"] = token
        conn.request("POST", path, body, headers)
        channel = conn.sock
        response = conn.getresponse()
        if deadline is None and channel.fileno() != -1:
            channel.settimeout(min(timeout, 15 if binary else 10))
        limit = (8 * 1024 * 1024 if path == "/lan/remote-control" else
                 (524288 if path == "/lan/test-window" else
                  (262144 if path == "/lan/file" else 65536)))
        if binary:
            limit = 1024 * 1024 + 1
        data = response.read(limit + 1)
        if binary and response.status == 200:
            if len(data) > limit or response.getheader("Content-Length") != str(len(data)):
                raise ValueError("传输响应不完整")
            return data
        if len(data) > limit:
            raise ValueError("响应超限")
        value = json.loads(data)
        if response.status != 200:
            code = value.get("error_code") if isinstance(value, dict) else None
            if not isinstance(code, str) or len(code) > 40:
                code = "remote_error"
            raise LanRequestError(code)
        return value
    finally:
        conn.close()


class LanRequestError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]


def protect(data, decrypt=False):
    if os.name != "nt":
        raise OSError("LAN 会话需要 Windows DPAPI")
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    output = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                         ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def record_path(name):
    if not name or len(name) > 128:
        raise ValueError("会话名无效")
    return Path.home() / ".remotectl" / "lan" / (hashlib.sha256(name.encode()).hexdigest() + ".bin")


def save_record(name, record):
    path = record_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = protect(json.dumps(record).encode())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_record(name):
    encrypted = record_path(name).read_bytes()
    expected = getattr(name, "session_id", None)
    if expected is not None and hashlib.sha256(encrypted).hexdigest() != expected:
        raise ValueError("会话已变化，请重新选择目标")
    record = json.loads(protect(encrypted, decrypt=True))
    private_ip(record["ip"])
    if record["expires"] <= time.time():
        raise ValueError("LAN 会话已过期")
    return record


def remove_record(name):
    record_path(name).unlink(missing_ok=True)
