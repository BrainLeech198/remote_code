import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch
from remotectl import updater


class UpdaterTests(TestCase):
    def test_versions(self):
        with patch.object(updater, "__version__", "0.9.1"):
            for tag, expected in (("v0.9.0", False), ("v0.10.0", True), ("v0.9.1", False)):
                with patch.object(updater, "open_github", return_value=io.BytesIO(json.dumps({"tag_name": tag}).encode())):
                    self.assertEqual(bool(updater.latest_release()), expected)
        for entry in (None, {"tag_name":"v1.0.0","prerelease":True}, {"tag_name":"other"}):
            with patch.object(updater, "open_github", return_value=io.BytesIO(json.dumps(entry).encode())):
                with self.assertRaises(ValueError):
                    updater.latest_release()

    def test_digest(self):
        blob = b"sample"
        name = "Remote-Code-Setup-1.0.1.exe"
        url = f"https://github.com/{updater.GITHUB_REPOSITORY}/releases/download/v1.0.1/{name}"
        asset = dict(name=name, browser_download_url=url, size=len(blob), state="uploaded",
                     digest="sha256:"+hashlib.sha256(blob).hexdigest())
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, "gettempdir", return_value=tmp):
            for raw in (blob, b"spoof!", b"cut", b"oversize"):
                with patch.object(updater, "open_github", return_value=io.BytesIO(raw)):
                    args = ("1.0.1", {"assets":[asset]}, Path(tmp)/"app", threading.Event(), lambda n: None)
                    if raw == blob:
                        update = updater.download_windows_update(*args)
                        self.assertEqual(update.installer.read_bytes(), blob)
                        update.discard()
                    else:
                        with self.assertRaises(ValueError):
                            updater.download_windows_update(*args)
                    self.assertFalse(list(Path(tmp).iterdir()))

    def test_unknown_install_never_launches(self):
        with patch.object(updater, "windows_install_dir", return_value=None), patch.object(updater.subprocess, "Popen") as launch:
            with self.assertRaises(ValueError):
                updater.launch_windows_update(updater.DownloadedUpdate(Path("test.exe"), "0"*64))
            launch.assert_not_called()

    def test_cancel_removes_staged_files(self):
        version = "1.2.3"
        name = f"Remote-Code-Setup-{version}.exe"
        url = f"https://github.com/{updater.GITHUB_REPOSITORY}/releases/download/v{version}/{name}"
        asset = dict(name=name, browser_download_url=url, state="uploaded", size=3,
                     digest="sha256:"+hashlib.sha256(b"abc").hexdigest())
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, "gettempdir", return_value=tmp):
            with patch.object(updater, "open_github", return_value=io.BytesIO(b"abc")):
                with self.assertRaises(InterruptedError):
                    updater.download_windows_update(version, {"assets":[asset]}, Path(tmp)/"app", stop, lambda n: stop.set())
            self.assertFalse(list(Path(tmp).iterdir()))
