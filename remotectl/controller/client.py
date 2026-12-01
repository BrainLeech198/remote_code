"""控制端 HTTP 客户端。

所有远程调用都 POST 到被控端 /exec，并返回统一信封。
连接信息优先级：显式参数 > 环境变量 > 命名/当前会话。
"""

import json
import urllib.error
import urllib.request

from ..core import envelope, session

DEFAULT_TIMEOUT = 620


class RemoteClient:
    def __init__(self, url, token, timeout=DEFAULT_TIMEOUT):
        if not url or not token:
            raise ValueError("url and token are required")
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_args(cls, args):
        """从 CLI 参数/环境变量/会话构造客户端。

        返回 (client, error_envelope)；成功时 error_envelope 为 None。
        """
        url, token, source = session.get_connection(
            getattr(args, "profile", None),
            getattr(args, "url", None),
            getattr(args, "token", None),
        )
        if not url or not token:
            return None, envelope.failure(
                "no_session",
                "no remote session configured; use 'session set NAME URL TOKEN' "
                "or set REMOTE_URL / REMOTE_TOKEN",
            )
        return cls(url, token), None

    def call(self, action, args=None, timeout=None):
        payload = json.dumps(
            {"action": action, "args": args or {}}, ensure_ascii=False
        ).encode("utf-8")
        request = urllib.request.Request(
            self.url + "/exec",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "X-Token": self.token,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(detail)
                if isinstance(parsed, dict) and "ok" in parsed:
                    return parsed
            except ValueError:
                pass
            code = "unauthorized" if exc.code == 403 else "remote_error"
            return envelope.failure(code, "HTTP %s: %s" % (exc.code, detail[:200]))
        except Exception as exc:
            return envelope.failure("connection_error", str(exc))
        try:
            result = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            return envelope.failure("remote_error", "invalid JSON from remote: %s" % exc)
        if not isinstance(result, dict) or "ok" not in result:
            return envelope.failure("remote_error", "unexpected response from remote")
        return result

    def exec_command(self, cmd, cwd=None, timeout=300):
        return self.call("exec", {"cmd": cmd, "cwd": cwd, "timeout": timeout})
