"""Nonblocking certificate confirmation and user-controlled LAN pairing."""
from concurrent.futures import ThreadPoolExecutor
import math
import secrets
import threading
import time
import tkinter as tk
from tkinter import ttk

from .controller.lan import Controller
from .core import lan


def grouped(value):
    return "  ".join(value[i:i+8] for i in range(0, len(value), 8))


class PairDialog:
    def __init__(self, parent, ip, port, display_name, on_connected=None, source_ip=None):
        self.target = (ip, port)
        self.display_name = display_name
        self.on_connected = on_connected
        self.controller = Controller(source_ip)
        self.cancelled = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pair")
        self.session_name = "LAN-" + secrets.token_hex(6)
        self.timer = self.deadline = self.code = None
        self.window = tk.Toplevel(parent)
        self.window.title("连接设备 · Remote Code")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(self.window, padding=18)
        frame.pack(fill="both", expand=True)
        self.step = tk.StringVar(value="1 / 4    正在建立 TLS 连接")
        self.status = tk.StringVar(value="正在获取对方证书，尚未发送配对申请。")
        self.digest = tk.StringVar()
        self.confirmed = tk.BooleanVar()
        ttk.Label(frame, textvariable=self.step, style="Title.TLabel").pack(anchor="w")
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=10)
        ttk.Label(row, text=f"{source_ip or '系统路由'} → {ip}:{port}").pack(side="left")
        ttk.Button(row, text="复制地址", command=self.copy).pack(side="right")
        ttk.Label(frame, text="证书指纹 · SHA-256").pack(anchor="w")
        ttk.Label(frame, textvariable=self.digest, font=("Consolas", 11), wraplength=420,
                  width=46).pack(anchor="w", pady=8)
        self.check = ttk.Checkbutton(frame, text="已与对方核对完整指纹", variable=self.confirmed,
                                     state="disabled", command=self.enable)
        self.check.pack(anchor="w")
        ttk.Label(frame, textvariable=self.status, wraplength=440).pack(anchor="w", pady=12)
        row = ttk.Frame(frame)
        row.pack(fill="x")
        self.button = ttk.Button(row, text="申请连接", style="Accent.TButton",
                                 state="disabled", command=self.begin)
        self.button.pack(side="right")
        ttk.Button(row, text="取消", command=self.close).pack(side="right", padx=6)
        self.submit(lambda: self.controller.inspect(ip, port), self.inspected)

    def copy(self):
        self.window.clipboard_clear()
        self.window.clipboard_append("%s:%s" % self.target)

    def enable(self):
        self.button.configure(state="normal" if self.confirmed.get() else "disabled")

    def fail(self, reason):
        self.step.set("未完成连接")
        self.status.set(reason)
        self.timer = None
        self.check.configure(state="disabled")
        self.button.configure(state="disabled")

    def submit(self, work, done):
        future = self.pool.submit(work)

        def check():
            if self.deadline:
                self.countdown()
            if not future.done():
                self.timer = self.window.after(100, check)
                return
            try:
                result = future.result()
            except FileExistsError:
                return self.fail("本机会话名冲突，请关闭后重新申请。")
            except TimeoutError:
                return self.fail("等待对端超时，请检查网络、网卡和端口。")
            except ConnectionRefusedError:
                return self.fail("连接被拒绝，请确认对方正在共享且端口正确。")
            except (ValueError, KeyError, OSError):
                return self.fail("未通过证书或会话检查，请重新核对指纹和授权有效期。")
            done(result)

        self.timer = self.window.after(50, check)

    def inspected(self, fingerprint):
        self.raw = fingerprint
        self.digest.set(grouped(fingerprint))
        self.step.set("2 / 4    确认设备身份")
        self.status.set("核对两端全部分组。指纹不符时请取消。")
        self.check.configure(state="normal")

    def begin(self):
        if not self.confirmed.get():
            return
        self.controller.confirm(self.raw)
        self.check.configure(state="disabled")
        self.button.configure(state="disabled")
        self.step.set("3 / 4    等待对方确认")
        self.status.set("正在发送配对申请…")
        name, display = self.session_name, self.display_name

        def request():
            if lan.record_path(name).exists():
                raise FileExistsError()
            return self.controller.begin(display)

        self.submit(request, self.wait)

    def wait(self, code):
        self.deadline = time.monotonic()+120
        self.code = code
        self.countdown()
        self.timer = self.window.after(900, self.poll)

    def countdown(self):
        left = max(0, math.ceil(self.deadline-time.monotonic()))
        self.status.set(f"核对码  {self.code}     ·     剩余 {left} 秒。请对方核对并选择授权范围。")

    def poll(self):
        if time.monotonic() >= self.deadline:
            return self.fail("配对申请已过期，请重新申请。")
        self.submit(lambda: self.controller.claim(self.session_name), self.claimed)

    def claimed(self, state):
        if state == "pending":
            self.timer = self.window.after(900, self.poll)
        elif state == "已保存":
            self.step.set("4 / 4    已配对 · 打开工作台")
            self.timer = None
            self.pool.shutdown(wait=False)
            if self.on_connected:
                self.on_connected(self)
            self.window.destroy()
        else:
            self.fail("对方拒绝了申请，或已批准其他控制端。")

    def close(self):
        if self.timer:
            self.window.after_cancel(self.timer)
        if not self.cancelled.is_set():
            self.cancelled.set()
            controller, name = self.controller, self.session_name

            def cleanup():
                # A claim may complete between the click and cancellation.
                if controller.granted_control is not None:
                    try:
                        controller.disconnect(name)
                    except (OSError, ValueError, KeyError):
                        pass
            self.pool.submit(cleanup)
            self.pool.shutdown(wait=False)
        self.window.destroy()
