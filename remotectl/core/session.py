"""会话与凭据存储。

控制端连接信息保存在用户目录 ~/.remotectl/sessions.json，不写入项目仓库。
被控端 token 保存在 ~/.remotectl/token.txt；两者均不应提交或分享。
"""

import json
import os
import re
import tempfile
from urllib.parse import urlsplit

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".remotectl")
SESSIONS_FILE = os.path.join(CONFIG_DIR, "sessions.json")
TOKEN_FILE = os.path.join(CONFIG_DIR, "token.txt")
BIN_DIR = os.path.join(CONFIG_DIR, "bin")


def ensure_config_dir():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    return CONFIG_DIR


def _empty_store():
    return {"active": None, "profiles": {}}


def _load_store():
    ensure_config_dir()
    if not os.path.exists(SESSIONS_FILE):
        return _empty_store()
    try:
        with open(SESSIONS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return _empty_store()
        data.setdefault("active", None)
        data.setdefault("profiles", {})
        if not isinstance(data["profiles"], dict):
            data["profiles"] = {}
        return data
    except (OSError, ValueError):
        return _empty_store()


def _atomic_write(path, text):
    ensure_config_dir()
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".remotectl-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _save_store(store):
    _atomic_write(SESSIONS_FILE, json.dumps(store, ensure_ascii=False, indent=2) + "\n")


def list_profiles():
    """返回 {name: {"url": ..., "token_masked": ...}} 与 active。"""
    store = _load_store()
    profiles = {}
    for name, profile in store["profiles"].items():
        token = str(profile.get("token", ""))
        profiles[name] = {
            "url": profile.get("url", ""),
            "token_masked": (token[:4] + "..." + token[-4:]) if len(token) > 8 else "***",
        }
    return {"active": store["active"], "profiles": profiles}


def set_profile(name, url, token):
    """新建或覆盖一个命名会话，并设为当前会话。"""
    store = _load_store()
    store["profiles"][name] = {"url": url.rstrip("/"), "token": token}
    store["active"] = name
    _save_store(store)
    return {"name": name, "url": url.rstrip("/"), "active": name}


def use_profile(name):
    store = _load_store()
    if name not in store["profiles"]:
        return False
    store["active"] = name
    _save_store(store)
    return True


def delete_profile(name):
    store = _load_store()
    if name not in store["profiles"]:
        return False
    del store["profiles"][name]
    if store["active"] == name:
        store["active"] = None
    _save_store(store)
    return True


def get_connection(name=None, url=None, token=None):
    """解析连接参数。

    优先级：显式参数 > 环境变量 REMOTE_URL/REMOTE_TOKEN > 命名/当前会话。
    返回 (url, token, source)；未配置时返回 (None, None, None)。
    """
    if url and token:
        return url.rstrip("/"), token, "arguments"

    env_url = os.environ.get("REMOTE_URL")
    env_token = os.environ.get("REMOTE_TOKEN")
    if env_url and env_token:
        return env_url.rstrip("/"), env_token, "environment"

    store = _load_store()
    target = name or store["active"]
    if not target:
        return None, None, None
    profile = store["profiles"].get(target)
    if not profile or not profile.get("url") or not profile.get("token"):
        return None, None, None
    return profile["url"], profile["token"], target


class NamedSessionError(Exception):
    """A safe classification for a strict, read-only named lookup."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _valid_base_url(value):
    if not isinstance(value, str) or not value or any(
        not char.isprintable() or char.isspace() or char in "\\?#"
        for char in value
    ):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        if (parts.scheme not in ("http", "https") or not host or "%" in host
                or parts.username is not None or parts.password is not None
                or (port is not None and not 1 <= port <= 65535)
                or parts.netloc.endswith(":")):
            return False
        if ":" in host:
            import ipaddress
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parts.netloc):
                return False
            ipaddress.IPv6Address(host)
        else:
            if not re.fullmatch(r"[^:\[\]]+(?::[0-9]+)?", parts.netloc):
                return False
            ascii_host = host.encode("idna").decode("ascii").rstrip(".")
            if not ascii_host or len(ascii_host) > 253 or any(
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in ascii_host.split(".")
            ):
                return False
        # urllib's request target must be ASCII.
        parts.path.encode("ascii")
        return True
    except (ValueError, UnicodeError):
        return False


def get_named_connection(name):
    """Read exactly one fresh named record without creating or repairing anything."""
    try:
        with open(SESSIONS_FILE, "r", encoding="utf-8") as handle:
            store = json.load(handle)
    except FileNotFoundError:
        raise NamedSessionError("no_session") from None
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise NamedSessionError("session_config_error") from None
    if not isinstance(store, dict) or not isinstance(store.get("profiles"), dict):
        raise NamedSessionError("session_config_error")
    profiles = store["profiles"]
    if name not in profiles:
        raise NamedSessionError("no_session")
    profile = profiles[name]
    if not isinstance(profile, dict):
        raise NamedSessionError("session_config_error")
    url, token = profile.get("url"), profile.get("token")
    if (not _valid_base_url(url) or not isinstance(token, str) or not token.strip()
            or any(not char.isprintable() or ord(char) > 255 for char in token)):
        raise NamedSessionError("session_config_error")
    return url, token


def load_agent_token():
    """被控端读取或创建本地 token。"""
    ensure_config_dir()
    if os.path.exists(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as handle:
                token = handle.read().strip()
            if token:
                return token
        except OSError:
            pass
    import secrets
    token = secrets.token_urlsafe(32)
    _atomic_write(TOKEN_FILE, token + "\n")
    return token


def reset_agent_token():
    """删除被控端 token，下次启动生成新 token。"""
    ensure_config_dir()
    if os.path.exists(TOKEN_FILE):
        os.unlink(TOKEN_FILE)
        return True
    return False
