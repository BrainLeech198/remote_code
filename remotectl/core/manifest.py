"""动作清单与参数 schema。

这是 AI agent 的能力自描述来源：控制端 `remotectl manifest`、被控端 `/manifest`
以及本地 API `/api/manifest` 都读取这里，确保三处契约一致。
"""

from .envelope import ERROR_CODES

SCHEMA_VERSION = "1.0"

# risk 仅供 agent 决策，不参与鉴权：
#   none   只读或无副作用
#   low    改变前台窗口/指针位置，可恢复
#   high   执行任意命令或批量动作，需谨慎
ACTIONS = {
    "health": {
        "summary": "检查被控端服务是否可达",
        "params": {},
        "returns": "被控端主机名、用户名与服务状态",
        "risk": "none",
        "platforms": ["windows", "linux", "macos"],
    },
    "capabilities": {
        "summary": "列出被控端当前平台实际支持的动作",
        "params": {},
        "returns": "平台名与动作支持表",
        "risk": "none",
        "platforms": ["windows", "linux", "macos"],
    },
    "manifest": {
        "summary": "返回完整动作 schema",
        "params": {},
        "returns": "动作清单、参数、风险级别、错误码",
        "risk": "none",
        "platforms": ["windows", "linux", "macos"],
    },
    "exec": {
        "summary": "在被控电脑上执行 shell 命令",
        "params": {
            "cmd": {"type": "string", "required": True, "description": "要执行的命令"},
            "cwd": {"type": "string", "required": False, "description": "工作目录"},
            "timeout": {"type": "integer", "required": False, "description": "超时秒数，默认 300"},
        },
        "returns": "exit、stdout、stderr、elapsed",
        "risk": "high",
        "platforms": ["windows", "linux", "macos"],
    },
    "windows": {
        "summary": "列出可见窗口标题与屏幕坐标",
        "params": {},
        "returns": "窗口数组：title、handle、x、y、width、height",
        "risk": "none",
        "platforms": ["windows"],
    },
    "resolution": {
        "summary": "读取主屏分辨率",
        "params": {},
        "returns": "width、height、x、y",
        "risk": "none",
        "platforms": ["windows", "linux", "macos"],
    },
    "screen": {
        "summary": "截取主屏并返回 JPEG base64",
        "params": {
            "max_width": {"type": "integer", "required": False, "description": "可选缩放宽度"},
        },
        "returns": "mime、width、height、base64、bytes",
        "risk": "none",
        "platforms": ["windows", "linux", "macos"],
    },
    "focus": {
        "summary": "按唯一标题关键词聚焦窗口",
        "params": {
            "title": {"type": "string", "required": True, "description": "窗口标题关键词，必须唯一匹配"},
        },
        "returns": "匹配到的标题与聚焦结果",
        "risk": "low",
        "platforms": ["windows"],
    },
    "click": {
        "summary": "单击屏幕坐标",
        "params": {
            "x": {"type": "integer", "required": True},
            "y": {"type": "integer", "required": True},
        },
        "returns": "实际点击坐标",
        "risk": "low",
        "platforms": ["windows"],
    },
    "double-click": {
        "summary": "双击屏幕坐标",
        "params": {
            "x": {"type": "integer", "required": True},
            "y": {"type": "integer", "required": True},
        },
        "returns": "实际点击坐标",
        "risk": "low",
        "platforms": ["windows"],
    },
    "drag": {
        "summary": "从起点拖拽到终点",
        "params": {
            "x1": {"type": "integer", "required": True},
            "y1": {"type": "integer", "required": True},
            "x2": {"type": "integer", "required": True},
            "y2": {"type": "integer", "required": True},
        },
        "returns": "起点与终点",
        "risk": "low",
        "platforms": ["windows"],
    },
    "scroll": {
        "summary": "在指定位置滚动滚轮",
        "params": {
            "x": {"type": "integer", "required": True},
            "y": {"type": "integer", "required": True},
            "delta": {"type": "integer", "required": True, "description": "正值向上，负值向下"},
        },
        "returns": "坐标与 delta",
        "risk": "low",
        "platforms": ["windows"],
    },
    "key": {
        "summary": "向当前前台窗口发送按键或组合键",
        "params": {
            "keys": {"type": "string", "required": True, "description": "如 F5、ENTER、ESC、CTRL+R、ALT+F4"},
        },
        "returns": "实际发送的 SendKeys 表达式",
        "risk": "low",
        "platforms": ["windows"],
    },
    "type": {
        "summary": "向当前前台窗口输入文字",
        "params": {
            "text": {"type": "string", "required": True},
        },
        "returns": "输入字符数",
        "risk": "low",
        "platforms": ["windows"],
    },
    "batch": {
        "summary": "顺序执行多个动作，共享同一执行锁",
        "params": {
            "actions": {
                "type": "array",
                "required": True,
                "description": "动作数组，每项为 {\"action\": 名称, \"args\": 参数对象}",
            },
        },
        "returns": "逐项结果数组",
        "risk": "mixed",
        "platforms": ["windows", "linux", "macos"],
    },
}


def get(action):
    """返回动作定义，不存在时返回 None。"""
    return ACTIONS.get(action)


def names():
    return sorted(ACTIONS.keys())


def build(platform=None):
    """构造完整 manifest 字典。"""
    result = {
        "schema_version": SCHEMA_VERSION,
        "actions": [
            {"name": name, **definition}
            for name, definition in sorted(ACTIONS.items())
        ],
        "error_codes": dict(ERROR_CODES),
    }
    if platform:
        result["platform"] = platform
        result["supported"] = [
            name for name, definition in sorted(ACTIONS.items())
            if platform in definition["platforms"]
        ]
    return result
