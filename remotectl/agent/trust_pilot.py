"""Opt-in, in-memory device identity pilot. No listener, token issuance or automatic login."""
from dataclasses import dataclass
import hashlib
import secrets
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@dataclass(frozen=True)
class Device:
    public_key: bytes
    name: str
    expires: float
    last_used: float | None = None

    @property
    def fingerprint(self):
        return hashlib.sha256(self.public_key).hexdigest()


class TrustPilot:
    """Evaluate signed possession and revocation, isolated from live LAN permissions.

    Each instance belongs to one sharing lifetime. Only local host actions may
    enable or approve. A proof is never an application session credential.
    """
    def __init__(self, server_der, clock=time.monotonic):
        self.binding = hashlib.sha256(server_der).digest()
        self.clock = clock
        self.enabled = False
        self.lock = threading.Lock()
        self.devices = {}
        self.pending = {}
        self.sessions = {}

    def enable(self):
        with self.lock:
            self.enabled = True

    def stop(self):
        with self.lock:
            self.enabled = False
            self.devices.clear()
            self.sessions.clear()
            self.pending.clear()

    def approve(self, public_key, name, lifetime, confirmed_fingerprint):
        if type(lifetime) is not int or not 1 <= lifetime <= 86400 or not name.isprintable() or not 1 <= len(name) <= 64:
            raise ValueError("invalid approval")
        Ed25519PublicKey.from_public_bytes(public_key)
        with self.lock:
            device = Device(public_key, name, self.clock()+lifetime)
            key = device.fingerprint
            if not self.enabled or key != confirmed_fingerprint:
                raise PermissionError()
            self._remove(key)
            self.devices[key] = device
            return key

    def _remove(self, key):
        self.devices.pop(key, None)
        self.pending.pop(key, None)
        self.sessions.pop(key, None)

    def revoke(self, key):
        with self.lock:
            self._remove(key)

    def _current(self, key):
        device = self.devices.get(key)
        if not self.enabled or not device or self.clock() >= device.expires:
            self._remove(key)
            raise PermissionError()
        return device

    def challenge(self, key):
        with self.lock:
            device = self._current(key)
            message = b"RemoteCode/view-only/v1\0" + self.binding + device.public_key + secrets.token_bytes(32)
            self.pending[key] = (message, self.clock()+30)
            return message

    def verify(self, key, signature):
        with self.lock:
            device = self._current(key)
            pending = self.pending.pop(key, None)
            if not pending or self.clock() >= pending[1]:
                raise PermissionError()
            try:
                Ed25519PublicKey.from_public_bytes(device.public_key).verify(signature, pending[0])
            except InvalidSignature:
                raise PermissionError() from None
            now = self.clock()
            self.devices[key] = Device(device.public_key, device.name, device.expires, now)
            lease = object()
            self.sessions[key] = (lease, min(device.expires, now+900))
            return lease

    def allows(self, key, lease, action):
        with self.lock:
            try:
                self._current(key)
            except PermissionError:
                return False
            current = self.sessions.get(key)
            return bool(action == "screen" and current and current[0] is lease and self.clock() < current[1])
