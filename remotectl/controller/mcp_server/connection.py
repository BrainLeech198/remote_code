"""One fresh named connection and one health request per invocation."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from typing import NamedTuple

from ...core import session
from ..client import RemoteClient, RequestDeadline, StrictRequestError, validate_strict_url
from . import results

HEALTH_TIMEOUT = 10
_WORKERS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mcp-health")
_SLOTS = threading.BoundedSemaphore(8)


class QueryResult(NamedTuple):
    data: dict | None
    code: str | None
    target: str | None


class _TargetState:
    """Publish a checked name once, and freeze it when the caller finishes."""

    def __init__(self):
        self._lock = threading.Lock()
        self._target = None
        self._closed = False

    def publish(self, profile, deadline):
        with self._lock:
            if self._closed or self._target is not None:
                raise StrictRequestError("timeout")
            deadline.remaining()
            self._target = profile

    def finish(self):
        with self._lock:
            self._closed = True
            return self._target


def _query(profile, timeout, deadline, target_state):
    try:
        url, token = session.get_named_connection(profile)
        validate_strict_url(url)
        if any(secret and secret in profile for secret in (url, url.rstrip("/"), token)):
            return None, "session_config_error"
        target_state.publish(profile, deadline)
        response = RemoteClient(url, token, timeout=timeout).health_once(deadline=deadline)
        return results.health_data(response, sensitive=(url, url.rstrip("/"), token))
    except (session.NamedSessionError, StrictRequestError) as exc:
        return None, exc.code
    except Exception:
        return None, "internal_error"
    finally:
        deadline.abort()


def _query_lan(profile, timeout, deadline, target_state):
    try:
        import base64
        from ...core import lan
        record = lan.load_record(profile)
        if any(value and value in profile for value in (record["token"], record["ip"])):
            return None, "session_config_error"
        target_state.publish(profile, deadline)
        response = lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                               "/lan/health", token=record["token"], deadline=deadline, source_ip=record.get("source_ip"))
        return results.health_data(response, sensitive=(record["token"], record["ip"]))
    except FileNotFoundError:
        return None, "no_session"
    except StrictRequestError as exc:
        return None, exc.code
    except (ValueError, KeyError, OSError):
        return None, "connection_error"
    except Exception:
        return None, "internal_error"
    finally:
        deadline.abort()


async def query_health(profile, *, lan_mode=False):
    """Keep blocking I/O off the event loop and bound outstanding work."""
    if not _SLOTS.acquire(blocking=False):
        return QueryResult(None, "timeout", None)
    deadline = RequestDeadline(HEALTH_TIMEOUT)
    target_state = _TargetState()
    try:
        future = _WORKERS.submit(_query_lan if lan_mode else _query,
                                 profile, HEALTH_TIMEOUT, deadline, target_state)
    except Exception:
        _SLOTS.release()
        return QueryResult(None, "internal_error", None)
    future.add_done_callback(lambda _: _SLOTS.release())
    try:
        data, code = await asyncio.wait_for(
            asyncio.shield(asyncio.wrap_future(future)), timeout=HEALTH_TIMEOUT)
        return QueryResult(data, code, target_state.finish())
    except TimeoutError:
        deadline.abort()
        future.cancel()
        return QueryResult(None, "timeout", target_state.finish())
    except asyncio.CancelledError:
        deadline.abort()
        target_state.finish()
        future.cancel()
        raise
