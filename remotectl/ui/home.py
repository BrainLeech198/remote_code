"""Qt controller for the LAN landing page and explicitly approved sessions."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import threading
from .. import updater

from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt
from PySide6.QtWidgets import QMessageBox, QInputDialog

from ..agent.lan import Service, CONTROL_ACTIONS
from ..controller.lan import Controller
from ..core import lan, mcp_sessions
from ..core.lan_discovery import Discovery


def ask(title, text):
    box = QMessageBox()
    box.setWindowTitle(title)
    box.setTextFormat(Qt.PlainText)
    box.setText(text)
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def launch(*args):
    root = Path(__file__).resolve().parents[2]
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd.extend(["-m", "remotectl.ui"])
    subprocess.Popen([*cmd, *args], cwd=root)


class Home(QObject):
    state = Signal(str, str, bool, list)
    result = Signal(object, object)
    message = Signal(str)
    progress = Signal(str)

    def __init__(self):
        super().__init__()
        self.service = Service()
        self.discovery = Discovery()
        self.name = socket.gethostname()[:64]
        self.interface = None
        self.busy = False
        self.closed = False
        self.cancelled = threading.Event()
        self.updating = False
        self.prompt = False
        self.sessions = {}
        self.pool = ThreadPoolExecutor(1)
        self.result.connect(self.finish)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)

    def start(self):
        items = lan.interfaces()
        if items:
            self.interface = min(items, key=lambda row: any(k in row[0].lower()
                                 for k in ("virtual", "vmware", "wsl", "vpn")))
            self.browse()
        self.refresh()
        self.timer.start(1000)
        if updater.windows_install_dir():
            QTimer.singleShot(4000, lambda: self.check_update(True))

    def browse(self):
        self.discovery.stop()
        server = self.service.server
        try:
            self.discovery.start(self.interface[1], self.name, server.server_address[1] if server else None)
        except Exception:
            self.message.emit("附近设备搜索失败，仍可手动输入地址")

    @Slot()
    def network(self):
        if self.service.server or self.busy:
            self.message.emit("请先停止共享或等待连接完成")
            return
        choices = {f"{n}  ·  {ip}": (n, ip) for n, ip in lan.interfaces()}
        if choices:
            key, ok = QInputDialog.getItem(None, "选择网卡", "本机网络", list(choices), 0, False)
            if ok:
                self.interface = choices[key]
                self.browse()
                self.refresh()

    @Slot()
    def share(self):
        if self.service.server:
            self.service.stop()
        elif self.interface:
            try:
                self.service.start(*self.interface, 0)
            except Exception:
                self.message.emit("共享失败，请检查网卡与端口")
                return
        else:
            self.message.emit("未检测到局域网地址")
            return
        self.browse()
        self.refresh()

    @Slot()
    def refresh(self):
        if self.closed or self.prompt:
            return
        server = self.service.server
        if server and not self.service.check_binding():
            self.discovery.stop()
            server = None
        ip = self.interface[1] if self.interface else "无可用网卡"
        label = "未共享"
        if server:
            ip += ":" + str(server.server_address[1])
            pair = server.pairing
            pending = pair.details()
            label = "共享中 · 等待授权"
            if pair.token:
                label = "已暂停" if pair.paused else "授权中 · " + (pair.partner_name or "远程设备")
            if pending:
                self.prompt = True
                try:
                    self.decide(pair, *pending[0])
                finally:
                    self.prompt = False
        rows = [dict(name=d.name, address=f"{d.ip}:{d.port}") for d in self.discovery.snapshot()]
        self.state.emit(ip, label, bool(server), rows)

    def decide(self, pair, ident, code, name):
        options = {"仅观看": {"screen"}, "桌面协作": CONTROL_ACTIONS - {"exec"},
                   "完全控制（允许 AI 托管）": CONTROL_ACTIONS}
        choice, ok = QInputDialog.getItem(None, "远程协助申请",
            f"请与对方核对六位码 {code}，选择本次权限（1 小时）", list(options), 0, False)
        actions = options.get(choice, set())
        warning = "对方及其 AI 可连续执行命令、读取和修改当前账号下的文件，无需逐项确认。" if "exec" in actions else (
            "键鼠操作也可启动程序、修改文件。" if "click" in actions else "对方能看到主屏幕。")
        allow = ok and ask("确认授权", f"{name} · {code}\n{choice}\n{warning}\n确认身份和权限后允许连接？")
        try:
            pair.decide(ident, code, allow, allow, actions=actions, duration=3600)
        except ValueError:
            self.message.emit("申请已失效，请重新连接")

    @Slot()
    def details(self):
        if not self.service.server:
            return
        pair = self.service.server.pairing
        if pair.token:
            pair.set_paused(not pair.paused)
            self.refresh()
        else:
            QMessageBox.information(None, "本机证书指纹", lan.fingerprint(self.service.der))

    def submit(self, work, callback):
        self.pool.submit(work).add_done_callback(lambda f: self.result.emit(f, callback))

    @Slot(object, object)
    def finish(self, future, callback):
        if self.closed:
            return
        try:
            callback(future.result())
        except Exception:
            self.busy = False
            self.message.emit("无法连接，请检查地址、对方授权和防火墙")

    @Slot(str)
    def connectTo(self, value):
        if self.busy:
            return
        self.busy = True
        self.message.emit("正在检查设备…")
        ip, _, port = value.strip().partition(":")
        client = Controller(self.interface[1] if self.interface else None)
        def inspected(fp):
            if not ask("核对设备", f"{value}\n{fp}\n请对方点击「指纹 / 暂停」核对完整指纹。确认一致？"):
                self.busy = False
                self.message.emit("已取消")
                return
            client.confirm(fp)
            self.submit(lambda: client.begin(self.name), wait)
        profile = "LAN-" + secrets.token_hex(8)
        def wait(code):
            self.message.emit("核对码 " + code + " · 等待对方同意")
            deadline = time.monotonic() + 120
            def poll():
                if not self.closed:
                    self.submit(lambda: client.claim(profile), claimed)
            def claimed(state):
                if state == "pending" and time.monotonic() < deadline:
                    QTimer.singleShot(850, poll)
                    return
                self.busy = False
                if state != "已保存":
                    self.message.emit("对方拒绝或申请已过期")
                    return
                ref, _ = mcp_sessions.bind(profile)
                self.sessions[profile] = (value, ref)
                self.message.emit("已连接 · " + value)
                if client.granted_control:
                    launch("--session", profile, ref.session_id)
            poll()
        self.submit(lambda: client.inspect(ip, port or "8765"), inspected)

    @Slot()
    def sessionsDialog(self):
        choices = {f"{value} · {name}": ref for name, (value, ref) in self.sessions.items()}
        if not choices:
            self.message.emit("暂无连接记录")
            return
        key, ok = QInputDialog.getItem(None, "本次连接", "选择设备", list(choices), 0, False)
        if ok:
            ref = choices[key]
            if ask("断开连接", f"断开 {key}？选择否可重新打开工作区。"):
                self.submit(lambda: Controller().disconnect(ref), lambda _: self.sessions.pop(str(ref), None))
            else:
                launch("--session", str(ref), ref.session_id)

    @Slot()
    def classic(self):
        launch("--classic")

    @Slot()
    def updateCheck(self):
        self.check_update(False)

    def check_update(self, quiet):
        if self.updating or self.closed:
            return
        self.updating = True
        def check():
            try:
                return updater.latest_release()
            except Exception:
                return False
        def found(info):
            self.updating = False
            if not info:
                if not quiet:
                    self.message.emit("已是最新版本" if info is None else "无法检查更新，请检查网络或发布源")
                return
            version, release = info
            directory = updater.windows_install_dir()
            if not directory:
                if ask("发现新版", f"{version} · 便携或源码版可从官方发布页下载。打开页面？"):
                    import webbrowser
                    webbrowser.open(updater.RELEASE_PAGE)
                return
            if not ask("发现新版", f"下载 Remote Code {version}？校验成功后会再次提示安装。"):
                return
            self.updating = True
            def download():
                try:
                    return updater.download_windows_update(version, release, directory, self.cancelled,
                        lambda n: self.message.emit(f"下载更新 {n}%"))
                except Exception:
                    return None
            self.submit(download, install)
        def install(update):
            self.updating = False
            if not update:
                self.message.emit("下载或校验失败，未启动安装")
                return
            if self.service.server or self.sessions:
                update.discard()
                self.message.emit("当前仍有连接或共享，请停止后再更新")
                return
            if not ask("安装更新", "校验通过。安装将退出 Remote Code 和本安装目录的 MCP，确认已保存工作？"):
                update.discard()
                self.message.emit("已取消更新")
                return
            updater.launch_windows_update(update)
            from PySide6.QtWidgets import QApplication
            QApplication.quit()
        self.submit(check, found)

    def close(self):
        self.closed = True
        self.cancelled.set()
        self.timer.stop()
        self.service.stop()
        self.discovery.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
