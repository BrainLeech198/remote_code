"""Binary protocol integration. Fixtures are temporary, Windows-only and loopback-only."""
import base64
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from remotectl.agent.lan import Server
from remotectl.agent.transfer import Folder, CHUNK, TransferError
from remotectl.controller.transfer import Copy, RemoteFolder
from remotectl.core import lan


@unittest.skipUnless(os.name=="nt", "Windows handle-relative directory access")
class TransferTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.local, self.remote = home/"测试 A", home/"测试 B"
        self.local.mkdir()
        self.remote.mkdir()
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        self.pair = server.pairing
        req = self.pair.begin()
        self.pair.decide(req["id"], req["code"], True)
        token = self.pair.claim(req["id"], req["secret"])["token"]
        record = dict(ip="127.0.0.1", port=server.server_address[1], token=token,
                      der=base64.b64encode(der).decode())
        self.enterContext(patch.object(lan, "load_record", return_value=record))
        self.a = Folder(self.local, writable=True)
        self.addCleanup(self.a.close)
        self.host = Folder(self.remote, writable=True)
        self.addCleanup(self.host.close)
        self.pair.share_folder(self.host)
        self.b = RemoteFolder("fixture")

    def test_binary_both_ways_and_lost_ack(self):
        self.b.mkdir("有 空格")
        for size in [0, 1024, CHUNK, CHUNK*2+1]:
            with self.subTest(size=size):
                data = os.urandom(size)
                name = f"有 空格/{size}.bin"
                (self.local/"source").write_bytes(data)
                original = self.b.append
                calls = []
                def lose_ack(*args):
                    result = original(*args)
                    calls.append(args[3])
                    if len(calls)==1:
                        raise ConnectionResetError()
                    return result
                with patch.object(self.b, "append", side_effect=lose_ack):
                    result = Copy().run(self.a, self.b, "source", name)
                self.assertEqual(calls, list(range(0, size, CHUNK)))
                self.assertEqual(hashlib.sha256(data).hexdigest(), result["sha256"])
                self.assertEqual((self.remote/name).read_bytes(), data)
                Copy().run(self.b, self.a, name, f"{size}.copy")
                self.assertEqual((self.local/f"{size}.copy").read_bytes(), data)

    def test_corruption_and_conflict_never_clobber(self):
        dest = self.remote/"safe.bin"
        dest.write_bytes(b"original")
        sha = hashlib.sha256(b"abc").hexdigest()
        self.b.append(dest.name, sha, 3, 0, b"xyz")
        with self.assertRaisesRegex(lan.LanRequestError, "checksum_mismatch"):
            self.b.commit(dest.name, sha, 3, True)
        self.assertEqual(dest.read_bytes(), b"original")
        self.b.resume(dest.name, sha, 3, reset=True)
        self.b.append(dest.name, sha, 3, 0, b"abc")
        with self.assertRaises(lan.LanRequestError):
            self.b.commit(dest.name, sha, 3)
        self.assertEqual(dest.read_bytes(), b"original")
        self.b.commit(dest.name, sha, 3, True)
        self.assertEqual(dest.read_bytes(), b"abc")

    def test_scope_and_revocation(self):
        for path in ("../escape", "C:/test", "f:stream", "NUL", "x.", "x ", ".env", "a\\b", "x~1"):
            with self.assertRaises(lan.LanRequestError):
                self.b.mkdir(path)
        (self.local/"private").write_bytes(b"test")
        os.link(self.local/"private", self.remote/"link")
        with self.assertRaises(lan.LanRequestError):
            self.b.read("link",0)
        self.pair.set_paused(True)
        with self.assertRaisesRegex(lan.LanRequestError, "paused"):
            self.b.listing(".")
        self.pair.set_paused(False)
        self.pair.share_folder(Folder(self.remote))
        with self.assertRaisesRegex(lan.LanRequestError, "grant_changed"):
            self.b.listing(".")
        self.b = RemoteFolder("fixture")
        with self.assertRaisesRegex(lan.LanRequestError, "unauthorized"):
            self.b.mkdir("blocked")
        self.pair.share_folder(None)
        with self.assertRaisesRegex(lan.LanRequestError, "unauthorized"):
            self.b.listing(".")
    @unittest.skipUnless(os.environ.get("REMOTECTL_LARGE_TEST") == "1", "opt-in disk-intensive run")
    def test_large_resume_concurrent_health(self):
        import time
        for size in (100*CHUNK, 1024*CHUNK):
            started = time.monotonic()
            path = self.local/"large.bin"
            target = self.remote/path.name
            block = os.urandom(CHUNK)
            digest = hashlib.sha256()
            with path.open("wb") as f:
                for i in range(size//CHUNK):
                    f.write(block)
                    digest.update(block)
            sha = digest.hexdigest()
            self.b.append(path.name, sha, size, 0, block)
            self.assertEqual(self.b.resume(path.name, sha, size)["offset"], CHUNK)
            job = Copy()
            from concurrent.futures import ThreadPoolExecutor
            checks = 0
            with ThreadPoolExecutor() as pool:
                future = pool.submit(job.run, self.a, self.b, path.name, path.name)
                while not future.done():
                    record = self.b.record
                    check = lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                                        "/lan/health", token=record["token"])
                    self.assertTrue(check["ok"])
                    checks += 1
                    time.sleep(.4)
                result = future.result()
            self.assertGreater(checks, 0)
            with target.open("rb") as stream:
                self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), sha)
            self.assertEqual(result["sha256"], sha)
            print(f"size={size} elapsed={time.monotonic()-started:.2f}s health={checks} SHA256={sha}",flush=True)
            target.unlink()
            path.unlink()
