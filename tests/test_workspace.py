import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from remotectl.agent.lan import Pairing
from remotectl.core import mcp_sessions


class WorkspaceTests(unittest.TestCase):
    def test_downgrade_session_bound(self):
        pair = Pairing()
        p = pair.begin("controller")
        pair.decide(p["id"], p["code"], True, True)
        token = pair.claim(p["id"], p["secret"])["token"]
        folder = Mock()
        pair.share_folder(folder)
        with self.assertRaises(ValueError):
            pair.restrict_to_view("wrong")
        self.assertTrue(pair.permits(token, "exec"))
        pair.set_paused(True)
        pair.restrict_to_view(token)
        pair.set_paused(False)
        self.assertFalse(pair.permits(token, "exec"))
        self.assertFalse(pair.permits(token, "click"))
        self.assertTrue(pair.permits(token, "screen"))
        folder.retire.assert_called_once()
        self.assertIsNone(pair.folder)

    def test_mcp_receipt_is_fresh_and_bound(self):
        ref = mcp_sessions.BoundSession("test", "a"*64)
        with tempfile.TemporaryDirectory() as tmp, patch.object(mcp_sessions, "directory", return_value=Path(tmp)), patch.object(mcp_sessions, "resolve", return_value=(ref, {})):
            Path(tmp,ref.session_id+".ref").touch()
            mcp_sessions.mark_checked(ref.session_id)
            self.assertTrue(mcp_sessions.recently_checked(ref, time.time()-1))
            for other in (mcp_sessions.BoundSession("test", "b"*64), mcp_sessions.BoundSession("other", "a"*64)):
                self.assertFalse(mcp_sessions.recently_checked(other, 0))
            self.assertFalse(mcp_sessions.recently_checked(ref, time.time()+1))
            with patch.object(time,"time",return_value=time.time()+62):
                self.assertFalse(mcp_sessions.recently_checked(ref, 0))

    def test_qt_copy_no_overwrite(self):
        try:
            from remotectl.ui.tools import copy_one
        except ModuleNotFoundError as exc:
            if exc.name == "PySide6":
                self.skipTest("Qt unavailable")
            raise
        from remotectl.agent.transfer import Folder
        from remotectl.controller.transfer import Copy
        import os
        if os.name != "nt":
            self.skipTest("Windows folder handles")
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp, "source.txt")
            local.write_bytes(b"synthetic fixture")
            root = Path(tmp, "shared")
            root.mkdir()
            folder = Folder(root, writable=True)
            try:
                copy_one(Copy(), folder, local, "remote.txt", True)
                local.write_bytes(b"preserve")
                with self.assertRaises(ValueError):
                    copy_one(Copy(), folder, local, "remote.txt", False)
                self.assertEqual(local.read_bytes(), b"preserve")
                copy_one(Copy(), folder, local.with_name("new.txt"), "remote.txt", False)
                self.assertEqual(local.with_name("new.txt").read_bytes(), b"synthetic fixture")
            finally:
                folder.close()

    def test_diagnostic_only_approval(self):
        try:
            from remotectl.ui import home
        except ModuleNotFoundError as exc:
            if exc.name == "PySide6":
                self.skipTest("Qt unavailable")
            raise
        pair = Pairing()
        self.addCleanup(pair.revoke)
        pending = pair.begin("A")
        with tempfile.TemporaryDirectory() as tmp, patch.object(home.QInputDialog, "getItem", side_effect=[
                ("AI 诊断（只读项目）", True), ("15 分钟", True)]), patch.object(
                home.QFileDialog, "getExistingDirectory", return_value=tmp), patch.object(home, "ask", return_value=True):
            Path(tmp, "sample.log").write_text("fixture")
            home.Home.decide(Mock(), pair, pending["id"], pending["code"], "A")
            token = pair.claim(pending["id"], pending["secret"])["token"]
            self.assertFalse(pair.permits(token, "screen"))
            self.assertFalse(pair.permits(token, "exec"))
            self.assertIn("fixture", str(pair.project_access.read("sample.log", 256)))
            pair.revoke()
            self.assertIsNone(pair.project_access)
