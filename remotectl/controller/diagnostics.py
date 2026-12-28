"""One-shot checks limited to the explicitly selected, saved LAN target."""
import base64
import os
from pathlib import Path
import shutil
import socket
import ssl
import time
import tomllib
import psutil

from .. import __version__
from ..codex_setup import mcp_command
from ..core import lan, mcp_sessions


def config_check():
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        executable, args, cwd = mcp_command()
        server = tomllib.loads(config.read_text("utf8"))["mcp_servers"]["remote-code"]
        if (server["args"] != args or Path(server["command"]) != executable
                or (cwd and Path(server["cwd"]) != cwd)):
            return "入口已变化，请重新接入 Codex"
        return "动态入口已配置"
    except (KeyError, ValueError, TypeError, OSError):
        return "未找到有效配置，请接入 Codex"


def mcp_running():
    for proc in psutil.process_iter(["name", "cmdline"]):
        info = proc.info
        args = info.get("cmdline") or []
        if "--sessions" in args and ((info["name"] or "").lower() == "remotecode-mcp.exe"
                                    or ("remotectl" in args and "mcp" in args)):
            return "检测到动态入口进程"
    return "未检测到动态入口进程"


def inspect_target(profile, interface=None, listening=False, timeout=4):
    """Return a redacted export and separately the local-only route display."""
    interfaces = lan.interfaces()
    report = {"本机版本": __version__, "共享服务": "监听中" if listening else "未开启",
              "私网接口数": len(interfaces), "指定网卡": "有效" if interface in interfaces else "未选或已变化",
              "可用空间 MiB": shutil.disk_usage(Path.home()).free // 1024**2,
              "MCP 配置": config_check(), "MCP 进程": mcp_running()}
    route = ""
    if not profile:
        report["目标检查"] = "请先在连接设备中选择会话"
        return report, route
    stage = "本地会话"
    start = time.monotonic()
    try:
        ref, record = mcp_sessions.bind(profile)
        report[stage] = "未过期"
        report["MCP 会话"] = "已接入" if any(i["session_id"] == ref.session_id
                                          for i in mcp_sessions.catalog()) else "当前会话未接入"
        der = base64.b64decode(record["der"], validate=True)
        ip, port = record["ip"], record["port"]
        stage = "目标 TCP 端口"
        with socket.create_connection((ip, port), timeout=timeout,
                                      source_address=lan.source_address(record.get("source_ip"))) as conn:
            local = conn.getsockname()[0]
            adapter = next((n for n, addr in interfaces if addr == local), "未知接口")
            route = f"{adapter} · {local} → {ip}:{port}"
            report["出口网卡"] = ("已绑定配对时选择的源地址" if record.get("source_ip") == local else
                                "与选择一致" if interface and interface[1] == local else
                                "由系统路由选择，和发现接口可能不同")
            report[stage] = "连接成功"
            stage = "TLS 握手和证书"
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))
            with context.wrap_socket(conn, server_hostname=ip) as tls:
                if tls.getpeercert(binary_form=True) != der:
                    raise ssl.SSLError()
                report[stage] = "证书匹配"
        stage = "远程会话"
        tick = time.monotonic()
        result = lan.request(ip, port, der, "/lan/status", token=record["token"], timeout=timeout, source_ip=record.get("source_ip"))
        report["状态查询 ms"] = round((time.monotonic()-tick)*1000, 2)
        if result.get("protocol") != 1:
            raise ValueError()
        report[stage] = "已认证"
        report["协议"] = "LAN 1"
        report["远程授权"] = ("暂停" if result.get("paused") else
                             "、".join(label for key, label in (
                                 ("health", "状态"), ("screen", "截图"), ("key", "按键"), ("type", "输入"),
                                 ("click", "点击"), ("shell", "Shell"), ("file_read", "读取目录"),
                                 ("file_write", "写入目录"), ("project_task", "项目任务"))
                                        if result["permissions"].get(key) is True))
        if report["MCP 会话"] != "已接入":
            report["建议"] = "选中本次会话并点击接入 Codex"
    except ssl.SSLError:
        report[stage] = "未通过，请现场核对证书和设备时间"
    except TimeoutError:
        report[stage] = "超时，请检查网络质量和端口"
    except ConnectionRefusedError:
        report[stage] = "连接被拒绝，请确认对方已开启共享"
    except lan.LanRequestError as exc:
        report[stage] = "请升级对端协议" if exc.code == "request_rejected" else "请重新核对授权"
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        report[stage] = "授权已过期，请重新配对" if "过期" in str(exc) else "无法验证，请检查会话或对端版本"
    report["总耗时 ms"] = round((time.monotonic()-start)*1000, 2)
    return report, route
