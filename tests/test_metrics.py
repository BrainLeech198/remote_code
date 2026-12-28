import base64
import threading
import unittest
from unittest.mock import patch

from remotectl.agent.lan import Server
from remotectl.controller.monitor import Monitor
from remotectl.core import lan
from remotectl.core.metrics import Metrics


class MetricTests(unittest.TestCase):
    def test_samples_and_sliding_window(self):
        now = [0]
        meter = Metrics(lambda: now[0])
        self.assertIsNone(meter.snapshot()["rtt"])
        for value in (10, 15, 20, None):
            now[0] += 1
            meter.enter()
            meter.leave(100, 200, value is None)
            meter.beat(value)
        snap = meter.snapshot()
        self.assertEqual((snap["p95"], snap["mean"], snap["jitter"], snap["loss"]), (20, 15, 5, 25))
        self.assertEqual((snap["sent"], snap["received"], snap["up"], snap["down"]), (400, 800, 100, 200))
        now[0] += 6
        self.assertEqual(meter.snapshot()["down"], 0)
        now[0] += 61
        self.assertIsNone(meter.snapshot()["mean"])
        self.assertEqual(meter.snapshot(300)["mean"], 15)

    def test_tls_heartbeat_pinning_and_revocation(self):
        der, key = lan.certificate("127.0.0.1")
        server = Server(("127.0.0.1", 0), lan.server_context(der, key))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        pair = server.pairing
        item = pair.begin("A")
        pair.decide(item["id"], item["code"], True)
        pair.claim(item["id"], item["secret"])
        record = dict(ip="127.0.0.1", port=server.server_address[1],
                      der=base64.b64encode(der), token=pair.token)
        monitor = Monitor("A")
        with patch.object(lan, "load_record", return_value=record):
            monitor.probe()
            elapsed = monitor.previous
            monitor.probe()
            self.assertEqual(pair.metrics.snapshot()["rtt"], elapsed)
            self.assertEqual(monitor.status, "已连接")
            self.assertGreater(monitor.snapshot(60)["received"], 0)
            self.assertFalse(monitor.control)
            with patch.object(lan, "request") as request:
                record["port"] += 1
                with self.assertRaises(ValueError):
                    monitor.probe()
                request.assert_not_called()
                record["port"] -= 1
            pair.revoke()
            monitor.run()
            self.assertIn("拒绝", monitor.status)
            self.assertEqual(monitor.attempt, 0)

    def test_backoff_is_bounded(self):
        monitor = Monitor("example")
        with patch.object(monitor, "probe", side_effect=TimeoutError), patch.object(
                monitor.stop, "wait") as wait:
            monitor.run()
        self.assertEqual(monitor.last_error[1], "连接超时")
        self.assertEqual(wait.call_count, 6)
        self.assertTrue(all(0 < call.args[0] <= 30 for call in wait.call_args_list))
        self.assertEqual(monitor.status, "已断开")
        self.assertEqual(monitor.snapshot(60)["loss"], 100)
