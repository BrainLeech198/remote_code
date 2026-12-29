"""Real local listeners, no tunnel or external connection."""
import contextlib
import io
import socket
import unittest
from unittest.mock import patch

from remotectl.__main__ import main
from remotectl.agent.runtime import AgentRuntime
from remotectl.core.ports import LocalServer


class PortTests(unittest.TestCase):
    def setUp(self):
        self.busy = self.enterContext(socket.socket())
        self.busy.bind(("127.0.0.1", 0))
        self.busy.listen()
        self.port = self.busy.getsockname()[1]

    def test_runtime_choice(self):
        runtime = AgentRuntime(self.port, token="fixture")
        self.addCleanup(runtime.stop)
        with self.assertRaises(OSError):
            runtime.start()
        self.assertIsNone(runtime.server)
        runtime.start(fallback=lambda: True)
        self.assertNotIn(runtime.port, (0, self.port))
        self.assertEqual(runtime.server.server_address, ("127.0.0.1", runtime.port))

    def test_tunnel_failure_releases_listener_and_can_retry(self):
        runtime = AgentRuntime(0, token="fixture")
        runtime.start()
        runtime.process = object()
        with patch("remotectl.agent.runtime.tunnel.stop_tunnel",
                   side_effect=[OSError("injected"), None]) as stop:
            with self.assertRaises(OSError):
                runtime.stop()
            self.assertIsNone(runtime.server)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", runtime.port))
                probe.listen()
            runtime.stop()
            runtime.stop()
            self.assertEqual(stop.call_count, 2)
            self.assertIsNone(runtime.process)

    def test_no_fallback_by_default(self):
        for role, flag in [("api", "--api-token"), ("serve", "--token")]:
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertEqual(main([role, flag, "private-value", "--port", str(self.port)]), 1)
            self.assertNotIn("private-value", errors.getvalue())
            self.assertIn("--port 0", errors.getvalue())

    def test_api_reports_bound_port(self):
        for args in (["--port", "0"], ["--port", str(self.port), "--auto-port"]):
            out = io.StringIO()
            with patch.object(LocalServer, "serve_forever", autospec=True) as serve, contextlib.redirect_stdout(out):
                self.assertEqual(main(["api", *args, "--api-token", "private-value"]), 0)
            server = serve.call_args.args[0]
            self.assertEqual(server.api_token, "private-value")
            port = server.server_address[1]
            self.assertNotIn(port, (0, self.port))
            self.assertIn(f"http://127.0.0.1:{port}", out.getvalue())
            self.assertNotIn("private-value", out.getvalue())

    def test_invalid_ports(self):
        for role in ("api", "serve", "gui"):
            for invalid in ("-1", "65536", "abc"):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as err:
                    main([role, "--port", invalid])
                self.assertEqual(err.exception.code, 2)
