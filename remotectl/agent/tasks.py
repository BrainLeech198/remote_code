"""Session-scoped, non-replaying task ledger. State is accessed under Pairing.lock."""
import hashlib
import json
import re
import threading
import time

from . import audit, remote_control

Error = remote_control.RemoteControlError


class Job:
    def __init__(self, ident, fingerprint, action):
        self.ident = ident
        self.fingerprint = fingerprint
        self.action = action
        self.state = "queued"
        self.cancelled = False
        self.created = time.time()
        self.started = self.finished = self.process = None
        self.live = {"stdout": bytearray(), "stderr": bytearray()}
        self.result = {}
        self.error = None

    def output(self, key):
        if self.finished:
            return self.result.get(key, "")
        return self.live[key][:remote_control.MAX_OUTPUT_BYTES].decode("utf8", errors="replace")

    def status(self):
        return dict(task_id=self.ident, action=self.action, state=self.state,
                    created=self.created, started=self.started, finished=self.finished,
                    exit_code=self.result.get("exit_code"), error_code=self.error,
                    truncated=self.result.get("truncated", False),
                    execution_ms=round(1000 * (self.finished-self.started), 2)
                    if self.finished and self.started else None)

    def cancel(self):
        if not self.finished:
            self.cancelled = True
            if self.process and self.process.poll() is None:
                self.process.terminate()


def cancel_all(pair):
    for job in pair.jobs.values():
        if not job.finished:
            job.cancelled = True


def work(pair, token, job, payload, ticket):
    journal = pair.journal
    state, error, result = "unknown", "result_unknown", {}
    try:
        with pair.lock:
            if job.cancelled:
                raise Error("cancelled")
            if not pair.permits(token, job.action):
                raise Error("unauthorized")
            job.state = "running"
            job.started = time.time()
            journal.change(ticket, "正在执行")
        if job.action == "exec":
            result = remote_control._exec(pair, token, payload, job=job)
        else:
            result = remote_control.execute(pair, token, payload)
        if result.get("timed_out"):
            state, error = "timeout", "command_timeout"
        elif result.get("exit_code"):
            state, error = "failed", "command_failed"
        else:
            state, error = "completed", None
    except Error as exc:
        state, error = "failed", exc.code
    except Exception:
        state, error = "unknown", "result_unknown"
    finally:
        with pair.lock:
            if job.cancelled:
                state, error = "cancelled", "cancelled"
            job.state, job.error, job.finished = state, error, time.time()
            if pair.authorized(token) and not job.cancelled:
                job.result = {key: result[key] for key in ("stdout", "stderr", "truncated", "exit_code")
                              if key in result}
            job.live.clear()
            pair.control_slot.release()
            if state == "cancelled":
                journal.change(ticket, "已取消", cancelled=True, finished=job.finished)
            else:
                journal.finish(ticket, 200 if error is None else 500,
                               {**result, "error_code": error}, 0, 0, state == "unknown")


def dispatch(pair, token, data, source):
    with pair.lock:
        if not pair.authorized(token) or pair.paused:
            raise Error("unauthorized")
        op = data.get("op")
        if op == "list":
            return {"tasks": [j.status() for j in list(pair.jobs.values())[-100:]
                              if pair.permits(token, j.action)]}
        ident = data.get("task_id")
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24,64}", ident):
            raise Error("bad_request")
        job = pair.jobs.get(ident)
        if op == "submit":
            payload = data.get("payload")
            if not isinstance(payload, dict) or payload.get("action") not in ("exec", "key", "type", "click", "scroll", "drag"):
                raise Error("bad_request")
            action = payload["action"]
            if not pair.permits(token, action):
                raise Error("unauthorized")
            fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).digest()
            if job:
                if fingerprint != job.fingerprint:
                    raise Error("request_conflict")
                return {**job.status(), "duplicate": True}
            # Never evict an id while its session can still execute requests.
            if len(pair.jobs) >= 2048 or not pair.control_slot.acquire(blocking=False):
                raise Error("busy")
            job = pair.jobs[ident] = Job(ident, fingerprint, action)
            ticket = pair.journal.begin(pair, source)
            pair.journal.change(ticket, "权限检查", request_id=ident, authenticated=True,
                                **audit.describe("/lan/remote-control", payload))
            pair.journal.change(ticket, "等待执行")
            try:
                threading.Thread(target=work, args=(pair, token, job, payload, ticket), daemon=True).start()
            except RuntimeError:
                pair.control_slot.release()
                job.state, job.finished, job.error = "failed", time.time(), "busy"
                pair.journal.finish(ticket, 500, {"error_code": "busy"}, 0, 0)
            return job.status()
        if not job or not pair.permits(token, job.action):
            raise Error("not_found")
        if op == "cancel":
            job.cancel()
        if op == "output":
            offset = data.get("offset", 0)
            if type(offset) is not int or not 0 <= offset <= 65536:
                raise Error("bad_request")
            fields = {k: job.output(k)[offset:offset+4096] for k in ("stdout", "stderr")}
            return {**job.status(), **fields, "offset": offset,
                    "next_offset": offset+4096 if any(len(job.output(k)) > offset+4096
                                                       for k in fields) else None}
        if op not in ("status", "cancel"):
            raise Error("bad_request")
        return job.status()
