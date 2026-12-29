import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops
from remotectl import branding


class BrandingTests(unittest.TestCase):
    def test_tray_preserves_logo_and_marks_sharing(self):
        with Image.open(branding.ICON) as ico:
            self.assertTrue({(16, 16), (32, 32), (64, 64), (256, 256)} <= ico.ico.sizes())
            expected = ico.ico.getimage((64, 64)).convert("RGBA")
        idle, sharing, connected = branding.tray_icons()
        self.assertEqual(idle.tobytes(), expected.tobytes())
        for marked in (sharing, connected):
            diff = ImageChops.difference(idle.convert("RGB"), marked.convert("RGB"))
            self.assertEqual(diff.getbbox(), (40, 40, 64, 64))
        self.assertNotEqual(sharing.tobytes(), connected.tobytes())

    def test_default_icon_for_windows(self):
        root = Mock()
        with patch.object(branding.sys, "platform", "win32"):
            branding.set_window_icon(root)
        root.iconbitmap.assert_called_once_with(default=str(branding.ICON))
