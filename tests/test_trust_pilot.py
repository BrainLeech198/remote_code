import hashlib
import unittest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from remotectl.agent.trust_pilot import TrustPilot


class TrustTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.signer = Ed25519PrivateKey.generate()
        self.pub = self.signer.public_key().public_bytes_raw()
        self.key = hashlib.sha256(self.pub).hexdigest()
        self.pilot = TrustPilot(b"fixture server", lambda: self.now)

    def approve(self):
        self.pilot.enable()
        self.pilot.approve(self.pub, "fixture", 3600, self.key)

    def connect(self):
        signature = self.signer.sign(self.pilot.challenge(self.key))
        return self.pilot.verify(self.key, signature)

    def test_default_off_and_separate_approval(self):
        with self.assertRaises(PermissionError):
            self.pilot.approve(self.pub, "test", 3600, self.key)
        self.pilot.enable()
        with self.assertRaises(PermissionError):
            self.pilot.approve(self.pub, "test", 3600, "not confirmed")

    def test_separate_expiry_and_reconnect(self):
        self.approve()
        first = self.connect()
        self.assertTrue(self.pilot.allows(self.key, first, "screen"))
        for action in ("exec", "key", "click", "file_read"):
            self.assertFalse(self.pilot.allows(self.key, first, action))
        self.now += 900
        self.assertFalse(self.pilot.allows(self.key, first, "screen"))
        second = self.connect()
        self.assertFalse(self.pilot.allows(self.key, first, "screen"))
        self.assertTrue(self.pilot.allows(self.key, second, "screen"))
        self.now += 2700
        with self.assertRaises(PermissionError):
            self.connect()

    def test_wrong_device_replay_and_timeout(self):
        self.approve()
        signature = Ed25519PrivateKey.generate().sign(self.pilot.challenge(self.key))
        with self.assertRaises(PermissionError):
            self.pilot.verify(self.key, signature)
        signature = self.signer.sign(self.pilot.challenge(self.key))
        self.pilot.verify(self.key, signature)
        with self.assertRaises(PermissionError):
            self.pilot.verify(self.key, signature)
        signature = self.signer.sign(self.pilot.challenge(self.key))
        self.now += 31
        with self.assertRaises(PermissionError):
            self.pilot.verify(self.key, signature)

    def test_revoke_and_stop(self):
        self.approve()
        lease = self.connect()
        signature = self.signer.sign(self.pilot.challenge(self.key))
        self.pilot.revoke(self.key)
        self.assertFalse(self.pilot.allows(self.key, lease, "screen"))
        self.approve()
        with self.assertRaises(PermissionError):
            self.pilot.verify(self.key, signature)
        lease = self.connect()
        self.pilot.stop()
        self.assertFalse(self.pilot.allows(self.key, lease, "screen"))
        self.pilot.enable()
        with self.assertRaises(PermissionError):
            self.connect()

    def test_server_identity_change(self):
        self.approve()
        lease = self.connect()
        changed = TrustPilot(b"changed")
        changed.enable()
        self.assertFalse(changed.allows(self.key, lease, "screen"))
        with self.assertRaises(PermissionError):
            changed.challenge(self.key)
