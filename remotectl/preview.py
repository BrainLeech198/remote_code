"""Selected-device preview. No input forwarding until explicit local opt-in."""
import io
import secrets
import time
import tkinter as tk
from tkinter import ttk
from PIL import Image, ImageTk

from .controller.frame_client import fetch
from .controller.task_client import call
from .core import mcp_sessions


class Preview:
    def __init__(self, desk):
        self.desk = desk
        self.page = desk.new("远程桌面")
        self.bound = self.frame = self.image = self.photo = self.start = None
        self.loading = False
        self.full = None
        self.sequence = 0
        self.next = 0
        self.name = None
        row = ttk.Frame(self.page)
        row.pack(fill="x")
        self.display = ttk.Combobox(row, width=12, state="readonly")
        self.display.pack(side="left")
        self.display.bind("<<ComboboxSelected>>", lambda _: self.reset_frame())
        for label, fn in (("显示器", self.enumerate), ("刷新", self.capture), ("全屏", self.fullscreen)):
            ttk.Button(row, text=label, command=fn).pack(side="left", padx=2)
        self.auto = tk.BooleanVar()
        ttk.Checkbutton(row, text="自动", variable=self.auto).pack(side="left")
        self.interval = tk.StringVar(value="3")
        ttk.Combobox(row, width=3, state="readonly", values=("1","2","3","5","10","30"),
                     textvariable=self.interval).pack(side="left")
        ttk.Label(row,text=" 秒").pack(side="left")
        self.control = tk.BooleanVar()
        ttk.Checkbutton(row, text="允许发送输入", variable=self.control).pack(side="right")
        options = ttk.Frame(self.page)
        options.pack(fill="x", pady=3)
        self.cap = tk.StringVar(value="1280")
        self.quality = tk.StringVar(value="80")
        self.region = tk.StringVar()
        for label, var, choices in (("最大宽度", self.cap,("0","800","1280","1600","1920","2560")),
                                    ("质量",self.quality,("40","60","80","90","95"))):
            ttk.Label(options,text=label).pack(side="left",padx=3)
            ttk.Combobox(options,width=6, textvariable=var, values=choices,state="readonly").pack(side="left")
        ttk.Label(options,text="区域 x,y,宽,高").pack(side="left", padx=3)
        ttk.Entry(options,textvariable=self.region,width=17).pack(side="left")
        self.keys = tk.StringVar()
        ttk.Entry(options,textvariable=self.keys,width=10).pack(side="left",padx=3)
        ttk.Button(options,text="发送快捷键",command=self.send_key).pack(side="left")
        self.note = tk.StringVar(value="请选择已配对会话。宽度 0 保留原始尺寸，区域留空显示整屏。")
        ttk.Label(self.page,textvariable=self.note,wraplength=760).pack(anchor="w")
        self.canvas = self.surface(self.page)

    def surface(self, parent):
        canvas = tk.Canvas(parent,width=480,height=230,background="#101d2c",highlightthickness=0)
        canvas.pack(fill="both",expand=True,pady=6)
        canvas.bind("<Configure>",lambda _: self.draw())
        canvas.bind("<ButtonPress-1>",self.down)
        canvas.bind("<ButtonRelease-1>",self.up)
        canvas.bind("<MouseWheel>",self.wheel)
        return canvas

    def selected(self):
        page = self.desk.page
        return page.sessions.get(page.session_picker.get())

    def reset_frame(self):
        self.sequence += 1
        self.control.set(False)
        self.frame = self.image = self.start = self.photo = None
        self.canvas.delete("all")
        if self.full:
            self.full_canvas.delete("all")

    def update(self):
        if self.name != self.selected():
            self.reset_frame()
            self.name = self.selected()
            self.bound = None
            self.display.set("")
            self.display.configure(values=())
            self.auto.set(False)
        if self.desk.active == str(self.page) and self.auto.get() and time.monotonic() >= self.next:
            self.capture()

    def request(self, work, done):
        if self.loading:
            return
        name = self.selected()
        if not name:
            self.note.set("请先选择配对会话")
            return
        self.loading = True
        sequence = self.sequence
        expected = self.bound
        started = time.monotonic()

        def run():
            try:
                ref, record = mcp_sessions.bind(name)
                if expected and ref.session_id != expected:
                    return None
                return ref.session_id, work(record)
            except Exception:
                return None

        def finish(reply):
            self.loading = False
            self.next = time.monotonic()+int(self.interval.get())
            if sequence != self.sequence or name != self.selected():
                return
            if not reply:
                self.auto.set(False)
                self.reset_frame()
                self.note.set("请求未确认，请核对目标、权限与连接。输入操作不会自动重试。")
                return
            self.bound, result = reply
            done(result, round(1000*(time.monotonic()-started)))

        self.desk.submit(run, finish)

    def enumerate(self):
        def display(result, ms):
            values = [m["display_id"] for m in result["displays"]]
            self.display.configure(values=values)
            self.display.current(0)
            self.reset_frame()
            self.note.set(f"已找到 {len(values)} 台显示器，选择后刷新")
        self.request(lambda r:fetch(r,"displays",{}), display)

    def capture(self):
        if self.start:
            return
        options = {"quality": int(self.quality.get()), "max_width": int(self.cap.get())}
        if self.display.get():
            options["display_id"] = self.display.get()
        if self.region.get().strip():
            try:
                region = [int(v.strip()) for v in self.region.get().split(",")]
                if len(region)!=4 or min(region)<0 or min(region[2:])==0:
                    raise ValueError()
                options["region"] = region
            except ValueError:
                self.auto.set(False)
                self.note.set("区域需要四个整数，例如 0,0,640,480")
                return

        def load(record):
            meta, raw = fetch(record,"capture",options)
            with Image.open(io.BytesIO(raw)) as image:
                return meta, image.convert("RGB")

        def show(result, ms):
            self.frame,self.image = result
            m = self.frame
            self.note.set(f"{m['display_id']}  ·  {m['screen_width']} × {m['screen_height']}  ·  "
                          f"{m['captured_at']}  ·  {ms} ms")
            self.draw()

        self.request(load,show)

    def draw(self):
        if self.image is None:
            return
        canvas = self.full_canvas if self.full else self.canvas
        w,h = canvas.winfo_width(),canvas.winfo_height()
        scale = min(w/self.image.width,h/self.image.height,1)
        width,height = max(1,int(self.image.width*scale)),max(1,int(self.image.height*scale))
        self.photo = ImageTk.PhotoImage(self.image.resize((width,height),Image.Resampling.BILINEAR))
        self.origin = ((w-width)//2,(h-height)//2)
        canvas.delete("all")
        canvas.create_image(*self.origin,image=self.photo,anchor="nw")
        if self.frame.get("cursor"):
            x,y = self.frame["cursor"]
            x = self.origin[0]+x*width/self.frame["screen_width"]
            y = self.origin[1]+y*height/self.frame["screen_height"]
            canvas.create_oval(x-5,y-5,x+5,y+5,outline="#28d9ff",width=2)

    def position(self,event):
        if not self.control.get() or not self.frame or not self.photo or self.loading or self.selected()!=self.name:
            return None
        x,y = event.x-self.origin[0],event.y-self.origin[1]
        if 0<=x<self.photo.width() and 0<=y<self.photo.height():
            return dict(x=x*self.image.width//self.photo.width(),y=y*self.image.height//self.photo.height(),
                        frame=self.frame["frame"])

    def down(self,event):
        self.start = self.position(event)

    def up(self,event):
        first,self.start = self.start,None
        last = self.position(event)
        if not first or not last or first["frame"]!=last["frame"]:
            return
        if first==last:
            self.send("remote_click", first)
        else:
            self.send("remote_drag",{**first,"x2":last["x"],"y2":last["y"]})

    def wheel(self,event):
        point = self.position(event)
        if point:
            self.send("remote_scroll",{**point,"delta":max(-1200,min(1200,event.delta))})

    def send_key(self):
        if self.keys.get() and self.control.get() and self.frame and self.name==self.selected():
            self.send("remote_key",{"keys":self.keys.get()})

    def send(self, action, args):
        def done(result,ms):
            if result.get("state")!="completed":
                self.reset_frame()
                self.note.set("操作未确认或坐标失效，请查询任务记录并重新截图")
            else:
                self.note.set(f"操作完成 · {ms} ms")
        self.request(lambda record:call(record,action,args,secrets.token_hex(12)),done)

    def fullscreen(self):
        if self.full:
            return
        self.full = tk.Toplevel(self.page)
        self.full.attributes("-fullscreen",True)
        self.full_canvas = self.surface(self.full)
        def leave(event=None):
            self.full.destroy()
            self.full = None
            self.draw()
        self.full.bind("<Escape>",leave)
        self.full.protocol("WM_DELETE_WINDOW",leave)
        self.full.focus_set()
