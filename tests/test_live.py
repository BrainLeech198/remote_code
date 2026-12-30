import base64
from contextlib import nullcontext
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from remotectl.agent.lan import Server
from remotectl.agent import live
from remotectl.controller.live import Queue, channel, frames
from remotectl.core import lan


class LiveTests(unittest.TestCase):
    def setUp(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.stop)
        self.pair = server.pairing
        pending = self.pair.begin()
        self.pair.decide(pending["id"], pending["code"], True, True)
        self.pair.claim(pending["id"], pending["secret"])
        self.record = dict(ip="127.0.0.1", port=server.server_address[1], token=self.pair.token,
                           der=base64.b64encode(der).decode())
        layout = [dict(x=-100, y=0, width=100, height=200)]
        self.enterContext(patch.object(live.frames, "capture", return_value=(layout, None, b"jpeg")))
        self.enterContext(patch.object(live.frames, "physical", nullcontext))
        self.enterContext(patch.object(live.frames, "displays", return_value=layout))
        self.state = live.Inputs(Mock())
        self.enterContext(patch.object(live, "Inputs", return_value=self.state))

    def test_duplex_pause(self):
        with channel(self.record, "video", {}) as (_, v):
            ident = v.read(32).decode()
            self.assertEqual(v.read(1), b"\x01")
            self.assertEqual(next(frames(v))[0], b"jpeg")
            result = lan.request(self.record["ip"], self.record["port"], base64.b64decode(self.record["der"]),
                                 "/lan/live/quality", {"stream": ident, "mode": "smooth"}, self.pair.token)
            self.assertEqual(result["mode"], "smooth")
            self.assertEqual(self.pair.live_mode, "smooth")
            with self.assertRaises(ValueError):
                live.configure(self.pair, self.pair.token, {"stream": "stale", "mode": "text"})
            with channel(self.record, "input", dict(stream=ident)) as (s, r):
                s.sendall(struct.pack("!BhHH", 1, 65, 0, 0))
                self.assertEqual(r.read(1), b"1")
                self.assertEqual(next(frames(v))[0], b"jpeg")
                self.pair.set_paused(True)
                s.sendall(struct.pack("!BhHH", 1, 66, 0, 0))
                self.assertFalse(r.read(1))
                self.assertFalse(self.state.keys)
                self.state.user.keybd_event.assert_called_with(65, 0, 2, 0)

    def test_denial(self):
        with self.assertRaises(ValueError), channel(dict(self.record, token="bad"), "video", {}):
            self.fail()

    def test_observe_only(self):
        self.pair.actions = frozenset({"screen"})
        with channel(self.record, "video", {}) as (_, v):
            ident = v.read(32).decode()
            self.assertEqual(v.read(1), b"\x00")
            with self.assertRaises(ValueError), channel(self.record, "input", dict(stream=ident)):
                self.fail()
        with self.assertRaises(ValueError), channel(self.record, "input", dict(stream="bad")):
            self.fail()

    def test_queue(self):
        q = Queue()
        for kind in (3, 3, 4, 3, 3, 5):
            q.put(kind)
        self.assertEqual([e[0] for e in q.items], [3, 4, 3, 5])
