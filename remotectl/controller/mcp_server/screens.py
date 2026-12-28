"""Display metadata and frame-bound actions for dynamic LAN sessions."""
import base64
import json
from mcp import types
from ..frame_client import fetch

FRAME = {"type":"string","minLength":16,"maxLength":64}
POS = {"type":"integer","minimum":0,"maximum":65535}
POINT = {"frame":FRAME, "x":POS, "y":POS}
CAPTURE = {"display_id":{"type":"string","maxLength":32},
           "max_width":{"type":"integer","minimum":0,"maximum":8192},
           "quality":{"type":"integer","minimum":30,"maximum":95}}
NAMES = {"remote_list_displays","remote_screenshot_region","remote_screenshot"}


def definitions(legacy):
    legacy[:] = [tool for tool in legacy if tool.name!="remote_screenshot"]
    for name, text, fields, required in (
        ("remote_list_displays","列出已授权设备的显示器和物理边界。",{},[]),
        ("remote_screenshot","按显示器截图，max_width 为 0 时保留原尺寸。操作时引用返回的 frame。", CAPTURE,[]),
        ("remote_screenshot_region","截取指定显示器内局部区域。region 为 [左,上,宽,高]，单位为物理像素。",
         {**CAPTURE,"region":{"type":"array","items":POS,"minItems":4,"maxItems":4}},["region"]),
        ("remote_scroll","在最新截图坐标处滚动，delta 为有符号滚轮量。",
         {**POINT,"delta":{"type":"integer","minimum":-1200,"maximum":1200}},[*POINT,"delta"]),
        ("remote_drag","在最新截图内从 x,y 拖至 x2,y2。",
         {**POINT,"x2":POS,"y2":POS},[*POINT,"x2","y2"])):
        legacy.append(types.Tool(name=name,description=text,
                                 inputSchema={"type":"object","properties":fields,"required":required,
                                              "additionalProperties":False}))


def call(record, name, args):
    if name=="remote_list_displays":
        return fetch(record,"displays",{})
    if name=="remote_screenshot_region" and "region" not in args:
        raise ValueError()
    meta, raw = fetch(record,"capture",args)
    meta.update(width=meta["image_width"],height=meta["image_height"])
    value = {"ok":True,"data":meta}
    return types.CallToolResult(structuredContent=value,content=[
        types.TextContent(type="text",text=json.dumps(value)),
        types.ImageContent(type="image",data=base64.b64encode(raw).decode("ascii"),mimeType="image/jpeg")])
