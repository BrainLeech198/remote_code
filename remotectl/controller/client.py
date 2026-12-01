"""控制端 HTTP 客户端。

所有动作经 /exec 下达；高风险动作自动处理两阶段授权，对上层 agent 仍表现为一次调用。
配对接口不需要 token，由被控端 GUI 显式批准后才签发会话 token。
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from ..core import envelope, session

DEFAULT_TIMEOUT = 620
APPROVAL_TIMEOUT = 120
POLL_INTERVAL = 0.5


def _http(url, method="GET", payload=None, token=None, timeout=DEFAULT_TIMEOUT):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["X-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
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


def request_pair(url, client_id=None, label="", timeout=10):
    """发起配对请求；不需要 token。"""
    return _http(
        url.rstrip("/") + "/pair/request", method="POST",
        payload={"client_id": client_id, "label": label}, timeout=timeout)


def pair_status(url, request_id, timeout=10):
    query = urllib.parse.urlencode({"request_id": request_id})
    return _http(url.rstrip("/") + "/pair/status?" + query, timeout=timeout)


def wait_for_pair(url, request_id, timeout=300):
    """轮询配对状态，直到批准/拒绝/过期。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = pair_status(url, request_id)
        if not last.get("ok"):
            return last
        status = (last.get("data") or {}).get("status")
        if status in ("approved", "rejected", "expired", "not_found"):
            return last
        time.sleep(POLL_INTERVAL)
    return last or envelope.failure("timeout", "pairing timed out")


class RemoteClient:
    def __init__(self, url, token, timeout=DEFAULT_TIMEOUT):
        if not url or not token:
            raise ValueError("url and token are required")
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_args(cls, args):
        """从 CLI 参数/环境变量/会话构造客户端。"""
        url, token, _source = session.get_connection(
            getattr(args, "profile", None),
            getattr(args, "url", None),
            getattr(args, "token", None),
        )
        if not url or not token:
            return None, envelope.failure(
                "no_session",
                "no remote session configured; use 'pair NAME --url URL' "
                "or 'session set NAME URL TOKEN'",
            )
        return cls(url, token), None

    def _post_exec(self, payload, timeout=None):
        return _http(self.url + "/exec", method="POST", payload=payload,
                     token=self.token, timeout=timeout or self.timeout)

    def _wait_for_approval(self, approval_id, timeout=None):
        query = urllib.parse.urlencode({"approval_id": approval_id})
        deadline = time.time() + (timeout or APPROVAL_TIMEOUT)
        last = None
        while time.time() < deadline:
            last = _http(self.url + "/approval/status?" + query,
                         token=self.token, timeout=10)
            if not last.get("ok"):
                return last
            status = (last.get("data") or {}).get("status")
            if status in ("approved", "rejected", "expired", "not_found"):
                return last
            time.sleep(POLL_INTERVAL)
        return last or envelope.failure("timeout", "approval timed out")

    def call(self, action, args=None, timeout=None):
        payload = {"action": action, "args": args or {}}
        result = self._post_exec(payload, timeout)
        if result.get("ok") is True or result.get("error_code") != "approval_required":
            return result
        data = result.get("data") or {}
        approval_id = data.get("approval_id")
        if not approval_id:
            return result
        decision = self._wait_for_approval(approval_id, timeout)
        status = (decision.get("data") or {}).get("status") if decision.get("ok") else None
        if status != "approved":
            return envelope.failure("approval_rejected",
                                    "高风险动作未被授权：%s" % status, action=action)
        payload["approval_id"] = approval_id
        payload["approval_token"] = (decision["data"] or {}).get("token")
        return self._post_exec(payload, timeout)

    def exec_command(self, cmd, cwd=None, timeout=300):
        return self.call("exec", {"cmd": cmd, "cwd": cwd, "timeout": timeout})
