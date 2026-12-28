"""Connection telemetry shared by both roles of a LAN desktop."""
import math
import time
import tkinter as tk
from tkinter import ttk

from .controller.monitor import Monitor


def show(value, unit=""):
    return "暂无数据" if value is None else f"{value}{unit}"


class NetworkView:
    def __init__(self, tabs, devices, sharing):
        self.monitor = None
        self.name = None
        self.page = ttk.Frame(tabs, padding=8)
        tabs.add(self.page, text="连接质量")
        self.client = ttk.Label(devices, text="未连接")
        self.client.pack(anchor="w")
        self.host = ttk.Label(sharing)
        self.host.pack(anchor="w")
        bar = ttk.Frame(self.page)
        bar.pack(fill="x")
        self.role = ttk.Combobox(bar, values=("控制其他设备", "本机共享"), state="readonly", width=14)
        self.role.current(0)
        self.role.pack(side="left")
        self.interval = ttk.Combobox(bar, values=("60 秒", "5 分钟", "30 分钟"), state="readonly", width=9)
        self.interval.current(0)
        self.interval.pack(side="left", padx=6)
        ttk.Button(bar, text="立即重连", command=self.reconnect).pack(side="left")
        ttk.Button(bar, text="停止探测", command=self.stop).pack(side="left", padx=4)
        self.info = ttk.Label(self.page, wraplength=590, justify="left")
        self.info.pack(anchor="w", pady=8)
        self.chart = tk.Canvas(self.page, background="#162739", highlightthickness=0, height=190)
        self.chart.pack(fill="both", expand=True)
        ttk.Label(self.page, wraplength=580, text="吞吐量按已认证的应用正文计算，未包含 TLS 和协议头。"
                  "延迟含建立连接、TLS 和心跳处理时间。本机共享显示对方上报的上一轮延迟。").pack(anchor="w")

    def stop(self):
        if self.monitor:
            self.monitor.stop.set()
            self.monitor = None
        self.client.configure(text="已停止心跳探测")

    def reconnect(self):
        if self.name and self.role.current() == 0:
            self.stop()
            self.monitor = Monitor(self.name, self.prefs)
            self.monitor.thread.start()

    def update(self, name, pairing):
        if self.name != name:
            self.stop()
            self.name = name
            self.role.current(0 if name else 1)
            self.reconnect()
        interval = (60, 300, 1800)[self.interval.current()]
        host = client = None
        if pairing and pairing.token and not pairing.claim_deadline:
            host = pairing.metrics.snapshot(interval, True)
            host["active_tasks"] = pairing.active_tasks()
            if host["last_s"] is None or host["last_s"] > 10:
                host["rtt"] = None
            self.host.configure(text=self.line(host))
            if not name:
                self.role.current(1)
        else:
            self.host.configure(text="")
        m = self.monitor
        if m:
            client = m.snapshot(interval)
            self.client.configure(text=m.status + "  " + self.line(client))
        elif not name:
            self.client.configure(text="未连接")
        self.chart.delete("all")
        state = ""
        if self.role.current() == 1:
            data = host
            if data:
                state = f"已配对 · {pairing.partner_name} · {show(data['peer'])} · " + (
                    "连续远程操作" if pairing.remote_control else "未授权连续操作")
        else:
            data = client
            if data:
                state = f"{name} · {m.status} · 恢复 {m.recoveries} 次"
                if m.attempt:
                    state += f" · {m.reason} · 第 {m.attempt} 次 · {max(0, math.ceil(m.next_at-time.monotonic()))} 秒"
        if data is None:
            self.info.configure(text="暂无数据，请先配对并选择会话")
            return
        d = data
        self.info.configure(text=state + " · 局域网直连\n" + self.line(d) +
                            f"\n平均 {show(d['mean'], ' ms')}    P95 {show(d['p95'], ' ms')}    "
                            f"抖动 {show(d['jitter'], ' ms')}    心跳失败 {show(d['loss'], '%')}"
                            f"\n累计 ↑ {show(d['sent'], ' B')}   ↓ {show(d['received'], ' B')}    "
                            f"失败 {show(d['failures'])} / 请求 {show(d['requests'])}"
                            f"\n监测 {d['seconds']} 秒    最近心跳 {show(d['last_s'], ' 秒前')}    活动请求 {show(d['active'])}"
                            f"    受管任务 {show(d['active_tasks'])}")
        self.draw(d, interval)

    @staticmethod
    def line(d):
        return f"延迟 {show(d['rtt'], ' ms')}    ↑ {show(d['up'], ' B/s')}    ↓ {show(d['down'], ' B/s')}"

    def draw(self, data, span):
        canvas = self.chart
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 20 or height < 40:
            return
        series = [("心跳 ms", "#72dbbd", data["latency"])]
        for i, (label, color) in enumerate((("上传 B/s", "#70bcff"), ("下载 B/s", "#c2a4ff"),
                                              ("失败次数", "#ff9678")), 1):
            series.append((label, color, [(b[0], b[i]) for b in data["traffic"]]))
        for index, (label, color, points) in enumerate(series):
            top = index * height / 4
            bottom = top + height / 4 - 4
            canvas.create_text(6, top+3, anchor="nw", text=label, fill=color)
            peak = max((v for _, v in points if v is not None), default=0)
            canvas.create_line(95, bottom, width, bottom, fill="#364c61")
            last = None
            for age, value in points:
                x = width - 3 - (width-100)*age/span
                if value is None:
                    canvas.create_line(x, top, x, bottom, fill="#ff9678")
                    last = None
                    continue
                y = bottom - (bottom-top-6)*value/max(peak, 1)
                if last and index == 0:
                    canvas.create_line(*last, x, y, fill=color)
                elif index and value:
                    canvas.create_line(x, bottom, x, y, fill=color, width=2)
                canvas.create_oval(x-1, y-1, x+1, y+1, fill=color, outline="")
                last = (x, y)
