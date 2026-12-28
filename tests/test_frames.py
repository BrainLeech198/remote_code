"""Synthetic desktop fixtures. No real capture, mouse or keyboard input."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from remotectl.agent import frames, remote_control

MONITORS = [dict(display_id="DISPLAY1",primary=True,x=0,y=0,width=1920,height=1080,scale_factor=1.25),
            dict(display_id="DISPLAY2",primary=False,x=-2560,y=0,width=2560,height=1440,scale_factor=1.5)]


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frames,"physical",return_value=nullcontext()))
        self.displays = self.enterContext(patch.object(frames,"displays",return_value=MONITORS))
        self.grab = self.enterContext(patch("PIL.ImageGrab.grab", return_value=Image.new("RGB",(800,400),"navy")))
        self.enterContext(patch.object(frames.ctypes, "windll", create=True))
        self.provider = Mock(platform="windows")
        self.provider.click.return_value = {"clicks":1}
        self.enterContext(patch.object(remote_control,"get_provider",return_value=self.provider))

    def test_region_on_secondary_and_stale_layout(self):
        from remotectl.agent.lan import Pairing
        pair = Pairing()
        pending = pair.begin("A")
        pair.decide(pending["id"],pending["code"],True,remote_control=True)
        token = pair.claim(pending["id"],pending["secret"])["token"]
        result = remote_control.execute(pair, token, {"action":"capture","region":[80,40,800,400],
                                                      "display_id":"DISPLAY2","max_width":400})
        self.grab.assert_called_once_with(bbox=(-2480,40,-1680,440),all_screens=True)
        self.assertEqual(result["image_height"],200)
        self.assertEqual(result["scale_factor"],1.5)
        self.assertNotIn("base64",pair.screen_frame)
        point = dict(action="click",frame=result["frame_id"],x=100,y=50)
        remote_control.execute(pair,token,point)
        self.provider.click.assert_called_once_with(-2280,140,count=1)
        remote_control.execute(pair,token,{**point,"action":"drag","x2":200,"y2":150})
        self.provider.drag.assert_called_once_with(-2280,140,-2080,340)
        remote_control.execute(pair,token,{**point,"action":"scroll","delta":120})
        self.provider.scroll.assert_called_once_with(-2280,140,120)
        self.displays.return_value = [MONITORS[0]]
        with self.assertRaisesRegex(remote_control.RemoteControlError,"frame_expired"):
            remote_control.execute(pair,token,point)
        self.assertEqual(self.provider.click.call_count,1)
        self.assertIsNone(pair.screen_frame)

    def test_scope_and_invalid_region(self):
        from remotectl.agent.lan import Pairing
        pair = Pairing()
        pending = pair.begin("fixture")
        pair.decide(pending["id"],pending["code"],True,True,actions={"screen"})
        with self.assertRaisesRegex(remote_control.RemoteControlError,"bad_request"):
            remote_control.execute(pair,pair.token,dict(action="capture",region=[0,0,3000,400]))
        self.grab.assert_not_called()
        with self.assertRaisesRegex(remote_control.RemoteControlError,"unauthorized"):
            remote_control.execute(pair,pair.token,dict(action="drag"))
        self.provider.drag.assert_not_called()
