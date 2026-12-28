"""One-session LAN desktop controls, enabled only by an on-device grant."""

import base64
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import threading

from ..platforms import get_provider
from . import frames


MAX_COMMAND_LENGTH = 8192
MAX_TEXT_LENGTH = 5000
MAX_OUTPUT_BYTES = 65536
FRAME_TTL = 180
SCREEN_MAX_WIDTH = 1600


class RemoteControlError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _provider():
    provider = get_provider()
    if provider.platform != "windows":
        raise RemoteControlError("unsupported")
    return provider


def _check_grant(pairing, token, action):
    with pairing.lock:
        if not pairing.permits(token, action):
            raise RemoteControlError("unauthorized")


def _read_output(stream):
    stream.seek(0)
    raw = stream.read(MAX_OUTPUT_BYTES + 1)
    return raw[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"), len(raw) > MAX_OUTPUT_BYTES


def _drain(pipe, output):
    with pipe:
        while chunk := pipe.read1(8192):
            # Continue draining after truncation so a full pipe cannot block exit.
            remaining = MAX_OUTPUT_BYTES + 1 - len(output)
            if remaining > 0:
                output.extend(chunk[:remaining])


def _exec(pairing, token, data, job=None):
    if set(data) - {"action", "command", "cwd", "timeout_seconds"}:
        raise RemoteControlError("bad_request")
    command = data.get("command")
    cwd = data.get("cwd")
    timeout = data.get("timeout_seconds", 60)
    if (not isinstance(command, str) or not command.strip() or "\0" in command
            or len(command) > MAX_COMMAND_LENGTH
            or (cwd is not None and (not isinstance(cwd, str) or not cwd.strip()
                                    or "\0" in cwd or len(cwd) > 1024))
            or not _integer(timeout, 1, 300)):
        raise RemoteControlError("bad_request")

    try:
        if cwd is not None and not Path(cwd).is_dir():
            raise RemoteControlError("not_found")
        if os.name != "nt":
            raise RemoteControlError("unsupported")
        script = (
            "$ErrorActionPreference = 'Stop'\n"
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            "$OutputEncoding = [Console]::OutputEncoding\n"
            "try {\n" + command + "\n"
            "  if ($null -ne $global:LASTEXITCODE) { exit $global:LASTEXITCODE }\n"
            "} catch { [Console]::Error.WriteLine($_.ToString()); exit 1 }\n"
        )
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            # Serialize launch and registration with local revocation.
            with pairing.lock:
                _check_grant(pairing, token, "exec")
                if job and job.cancelled:
                    raise RemoteControlError("cancelled")
                process = subprocess.Popen(
                    ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                    cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if job else stdout,
                    stderr=subprocess.PIPE if job else stderr,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                pairing.active_commands.add(process)
                if job:
                    job.process = process
            readers = []
            if job:
                for key, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
                    reader = threading.Thread(target=_drain, args=(pipe, job.live[key]), daemon=True)
                    reader.start()
                    readers.append(reader)
            started = time.monotonic()
            timed_out = False
            try:
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    process.kill()
                    process.wait(timeout=2)
                    exit_code = None
            finally:
                with pairing.lock:
                    pairing.active_commands.discard(process)
                    if job:
                        job.process = None
            if job:
                for reader in readers:
                    reader.join(timeout=.5)
                out, err = job.output("stdout"), job.output("stderr")
                out_truncated, err_truncated = (len(job.live[k]) > MAX_OUTPUT_BYTES or readers[i].is_alive()
                                                for i, k in enumerate(("stdout", "stderr")))
            else:
                out, out_truncated = _read_output(stdout)
                err, err_truncated = _read_output(stderr)
        _check_grant(pairing, token, "exec")
        return {"command": command, "cwd": cwd, "exit_code": exit_code,
                "stdout": out, "stderr": err, "timed_out": timed_out,
                "truncated": out_truncated or err_truncated,
                "elapsed_seconds": round(time.monotonic() - started, 2)}
    except RemoteControlError:
        raise
    except (OSError, subprocess.SubprocessError):
        raise RemoteControlError("execution_failed") from None


def _screen(pairing, token, data):
    if set(data) - {"action", "max_width"}:
        raise RemoteControlError("bad_request")
    max_width = data.get("max_width", 1280)
    if not _integer(max_width, 480, SCREEN_MAX_WIDTH):
        raise RemoteControlError("bad_request")
    provider = _provider()
    resolution = provider.resolution()
    image = provider.screen(max_width=max_width)
    if (not isinstance(image, dict) or image.get("mime") != "image/jpeg"
            or not isinstance(image.get("base64"), str)
            or type(image.get("width")) is not int or image["width"] <= 0
            or type(image.get("height")) is not int or image["height"] <= 0
            or not isinstance(resolution, dict)
            or type(resolution.get("width")) is not int or resolution["width"] <= 0
            or type(resolution.get("height")) is not int or resolution["height"] <= 0):
        raise RemoteControlError("capture_failed")
    try:
        raw = base64.b64decode(image["base64"], validate=True)
    except (ValueError, TypeError):
        raise RemoteControlError("capture_failed") from None
    if not raw or len(raw) > 5 * 1024 * 1024:
        raise RemoteControlError("capture_failed")
    frame = secrets.token_urlsafe(18)
    captured = {
        "frame": frame, "at": time.monotonic(), "image_width": image["width"],
        "image_height": image["height"], "screen_x": int(resolution.get("x", 0)),
        "screen_y": int(resolution.get("y", 0)),
        "screen_width": int(resolution["width"]), "screen_height": int(resolution["height"]),
    }
    with pairing.lock:
        if not pairing.permits(token, "screen"):
            raise RemoteControlError("unauthorized")
        pairing.screen_frame = captured
    return {**captured, "mime": "image/jpeg", "base64": image["base64"]}


def _click(pairing, token, data):
    if set(data) != {"action", "frame", "x", "y"}:
        raise RemoteControlError("bad_request")
    frame, x, y = data["frame"], data["x"], data["y"]
    if (not isinstance(frame, str) or not 16 <= len(frame) <= 64
            or not _integer(x, 0, 20000) or not _integer(y, 0, 20000)):
        raise RemoteControlError("bad_request")
    provider = _provider()
    resolution = provider.resolution()
    with pairing.lock:
        if not pairing.permits(token, "click"):
            raise RemoteControlError("unauthorized")
        captured = pairing.screen_frame
        if (not captured or captured["frame"] != frame
                or time.monotonic() - captured["at"] > FRAME_TTL):
            raise RemoteControlError("frame_expired")
        if any(resolution.get(k, 0) != captured["screen_" + k] for k in ("x", "y", "width", "height")):
            pairing.screen_frame = None
            raise RemoteControlError("frame_expired")
        if x >= captured["image_width"] or y >= captured["image_height"]:
            raise RemoteControlError("bad_request")
        actual_x = captured["screen_x"] + min(captured["screen_width"] - 1,
            round(x * captured["screen_width"] / captured["image_width"]))
        actual_y = captured["screen_y"] + min(captured["screen_height"] - 1,
            round(y * captured["screen_height"] / captured["image_height"]))
        result = provider.click(actual_x, actual_y, count=1)
    _check_grant(pairing, token, "click")
    return {"frame": frame, "image_x": x, "image_y": y, **result}


def _keyboard(pairing, token, data, action):
    key = "text" if action == "type" else "keys"
    if set(data) != {"action", key}:
        raise RemoteControlError("bad_request")
    value = data[key]
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT_LENGTH:
        raise RemoteControlError("bad_request")
    provider = _provider()
    _check_grant(pairing, token, action)
    result = provider.type_text(value) if action == "type" else provider.key(value)
    _check_grant(pairing, token, action)
    return result


def execute(pairing, token, data):
    """Run one of the four locally approved control capabilities."""
    if not isinstance(data, dict) or not isinstance(data.get("action"), str):
        raise RemoteControlError("bad_request")
    action = data["action"]
    permission = "screen" if action in ("displays", "capture") else action
    _check_grant(pairing, token, permission)
    try:
        if action in ("displays", "capture"):
            try:
                result = frames.capture(data)
            except ValueError as exc:
                raise RemoteControlError(str(exc)) from None
            with pairing.lock:
                _check_grant(pairing, token, permission)
                if action == "capture":
                    pairing.screen_frame = {k: v for k,v in result.items() if k != "base64"}
                    result.pop("layout")
            return result
        if action in ("click", "drag", "scroll"):
            with pairing.lock:
                _check_grant(pairing, token, permission)
                frame = pairing.screen_frame
                if (not frame or frame["frame"] != data.get("frame")
                        or time.monotonic()-frame["at"] > FRAME_TTL):
                    raise RemoteControlError("frame_expired")
                if "layout" in frame:
                    try:
                        return frames.pointer(_provider(), frame, data)
                    except ValueError as exc:
                        pairing.screen_frame = None
                        raise RemoteControlError(str(exc)) from None
                if action != "click":
                    raise RemoteControlError("frame_expired")
        if action == "exec":
            return _exec(pairing, token, data)
        if action == "screen":
            return _screen(pairing, token, data)
        if action == "click":
            return _click(pairing, token, data)
        if action in ("type", "key"):
            return _keyboard(pairing, token, data, action)
        raise RemoteControlError("bad_request")
    except RemoteControlError:
        raise
    except Exception:
        code = {"exec": "execution_failed", "screen": "capture_failed"}.get(
            action, "action_failed")
        raise RemoteControlError(code) from None
