"""控制端 HTTP 客户端。

所有动作经 /exec 下达；高风险动作自动处理两阶段授权，对上层 agent 仍表现为一次调用。
配对接口不需要 token，由被控端 GUI 显式批准后才签发会话 token。
"""

import http.client
import ipaddress
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..core import envelope, session

DEFAULT_TIMEOUT = 620
APPROVAL_TIMEOUT = 120
POLL_INTERVAL = 0.5
STRICT_RESPONSE_LIMIT = 64 * 1024


class StrictRequestError(Exception):
    """A safe error code from a single strict request."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RequestDeadline:
    """A request-wide deadline and a socket that the waiter can interrupt."""

    def __init__(self, timeout):
        self.expires = time.monotonic() + timeout
        self._lock = threading.Lock()
        self._aborted = False
        self._socket = None

    def remaining(self):
        with self._lock:
            remaining = self.expires - time.monotonic()
            if self._aborted or remaining <= 0:
                raise StrictRequestError("timeout")
            return remaining

    def attach(self, sock):
        with self._lock:
            if self._aborted or time.monotonic() >= self.expires:
                sock.close()
                raise StrictRequestError("timeout")
            self._socket = sock

    def abort(self):
        with self._lock:
            self._aborted = True
            sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass
            try:
                sock.close()
            except OSError:
                pass

    def connect(self, address, timeout=None, source_address=None):
        # The operating system resolver may block until getaddrinfo returns.
        self.remaining()
        addresses = socket.getaddrinfo(*address, 0, socket.SOCK_STREAM)
        last_error = None
        for family, kind, proto, _, destination in addresses:
            remaining = self.remaining()
            sock = socket.socket(family, kind, proto)
            try:
                self.attach(sock)
                if (family == socket.AF_INET6 and
                        ipaddress.IPv6Address(destination[0]).ipv4_mapped is not None):
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                sock.settimeout(remaining)
                if source_address:
                    sock.bind(source_address)
                sock.connect(destination)
                return sock
            except OSError as exc:
                last_error = exc
                sock.close()
        self.remaining()
        raise last_error or OSError("no usable address")


class _DeadlineHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline
        self._create_connection = deadline.connect


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline
        self._create_connection = deadline.connect

    def connect(self):
        http.client.HTTPConnection.connect(self)
        hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(
            self.sock, server_hostname=hostname, do_handshake_on_connect=False)
        self._deadline.attach(self.sock)
        self.sock.settimeout(self._deadline.remaining())
        self.sock.do_handshake()


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def http_open(self, request):
        return self.do_open(
            lambda host, **kw: _DeadlineHTTPConnection(host, deadline=self.deadline, **kw),
            request)


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, request):
        return self.do_open(
            lambda host, **kw: _DeadlineHTTPSConnection(host, deadline=self.deadline, **kw),
            request, context=self._context)


def _is_loopback_host(host):
    """Classify without DNS and reject ambiguous OS-specific numeric forms."""
    if not host:
        raise StrictRequestError("session_config_error")
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise StrictRequestError("session_config_error") from None
    candidate = ascii_host.rstrip(".")
    if candidate.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        # AI_NUMERICHOST forbids name resolution. Reject noncanonical numeric
        # forms before urllib can pass them to a proxy.
        try:
            socket.getaddrinfo(candidate, None, 0, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)
        except (socket.gaierror, UnicodeError):
            try:
                socket.inet_aton(candidate)
            except (OSError, UnicodeError):
                return False
        raise StrictRequestError("session_config_error") from None
    if candidate != host:
        raise StrictRequestError("session_config_error")
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or (mapped is not None and mapped.is_loopback)


def validate_strict_url(url):
    """Reject ambiguous numeric hosts before publishing a checked target."""
    return _is_loopback_host(urllib.parse.urlsplit(url).hostname)


def _strict_open(request, timeout, deadline):
    handlers = [_NoRedirect(), _DeadlineHTTPHandler(deadline), _DeadlineHTTPSHandler(deadline)]
    # Loopback requests must never be sent through a configured proxy.
    if validate_strict_url(request.full_url):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def _http(url, method="GET", payload=None, token=None, timeout=DEFAULT_TIMEOUT, *, strict=False,
          deadline=None):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["X-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    if strict:
        if deadline is None:
            raise ValueError("strict requests require a deadline")
        try:
            with _strict_open(request, deadline.remaining(), deadline) as response:
                if not 200 <= response.status < 300:
                    raise StrictRequestError("remote_error")
                body = response.read(STRICT_RESPONSE_LIMIT + 1)
        except urllib.error.HTTPError as exc:
            try:
                code = "unauthorized" if exc.code in (401, 403) else "remote_error"
                if exc.code == 403:
                    try:
                        raw = exc.read(STRICT_RESPONSE_LIMIT + 1)
                    except (OSError, http.client.HTTPException):
                        raw = b""
                    if len(raw) <= STRICT_RESPONSE_LIMIT:
                        try:
                            detail = json.loads(raw.decode("utf-8"))
                            if isinstance(detail, dict) and detail.get("ok") is False and detail.get("error_code") == "forbidden":
                                code = "forbidden"
                        except (ValueError, UnicodeError, RecursionError):
                            pass
            finally:
                exc.close()
            raise StrictRequestError(code) from None
        except http.client.HTTPException:
            deadline.remaining()
            raise StrictRequestError("remote_error") from None
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            deadline.remaining()
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            code = "timeout" if isinstance(reason, TimeoutError) else "connection_error"
            raise StrictRequestError(code) from None
        if len(body) > STRICT_RESPONSE_LIMIT:
            raise StrictRequestError("remote_error")
        try:
            result = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise StrictRequestError("remote_error") from None
        if not isinstance(result, dict):
            raise StrictRequestError("remote_error")
        return result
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

    def health_once(self, *, deadline):
        """Send one authenticated health request without redirects or approval retries."""
        return _http(self.url + "/exec", method="POST",
                     payload={"action": "health", "args": {}}, token=self.token,
                     timeout=self.timeout, strict=True, deadline=deadline)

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
