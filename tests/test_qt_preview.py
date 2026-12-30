import unittest
from unittest.mock import Mock, patch

try:
    from remotectl.ui.__main__ import Preview
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("optional Qt dependencies missing")


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.view = Preview("test")
        self.addCleanup(self.view.pool.shutdown)
        self.view.meta = dict(frame="test-frame", image_width=1920, image_height=1080)

    def test_bounds_and_wheel(self):
        with patch.object(self.view, "submit") as submit:
            self.view.pointer(1, .5, 0)
            self.view.pointer(-.1, .5, 0)
            submit.assert_not_called()
            self.view.pointer(.5, .25, 3000)
            submit.assert_called_once_with(dict(frame="test-frame", x=960, y=270, delta=1200))

    def test_expired_session_stops_capture(self):
        future = Mock()
        future.result.side_effect = ValueError("expired")
        self.view.finish(future)
        self.assertIsNone(self.view.meta)
        self.assertFalse(self.view.timer.isActive())

    def test_no_replay(self):
        self.view.busy = True
        self.view.parent_window = Mock()
        with patch.object(self.view, "submit") as submit:
            self.view.pointer(.5, .5, 0)
            submit.assert_not_called()
            self.view.parent_window.setProperty.assert_called_once()
