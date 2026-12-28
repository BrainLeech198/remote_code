"""Validated frame protocol shared by the Windows workspace and dynamic MCP."""
import base64
import io
import re

from ..core import lan


def fetch(record, action, args):
    if "action" in args:
        raise ValueError()
    result = lan.request(record["ip"], record["port"], base64.b64decode(record["der"], validate=True),
                         "/lan/remote-control", {"action":action, **args}, record["token"], timeout=20, source_ip=record.get("source_ip"))
    if not isinstance(result, dict):
        raise ValueError()
    if action == "displays":
        values = result["displays"]
        if not isinstance(values,list) or not 1<=len(values)<=64:
            raise ValueError()
        for display in values:
            if not isinstance(display,dict) or set(display) != {"display_id","x","y","width","height",
                                                               "primary","scale_factor"}:
                raise ValueError()
            if not re.fullmatch("[A-Za-z0-9_-]{1,32}", display["display_id"]):
                raise ValueError()
            if any(type(display[k]) is not int for k in ("x","y","width","height")):
                raise ValueError()
            if type(display["primary"]) is not bool or not isinstance(display["scale_factor"],(float,int,type(None))):
                raise ValueError()
        return result
    from PIL import Image
    if (result.get("mime")!="image/jpeg" or result["frame"]!=result["frame_id"]
            or not re.fullmatch("[A-Za-z0-9_-]{16,64}",result["frame"])
            or not re.fullmatch("[A-Za-z0-9_-]{1,32}",result["display_id"])):
        raise ValueError()
    raw = base64.b64decode(result.pop("base64"), validate=True)
    if not raw or len(raw)>5*1024**2 or record["token"] in str(result):
        raise ValueError()
    with Image.open(io.BytesIO(raw), formats=["JPEG"]) as image:
        if image.size != (result["image_width"],result["image_height"]) or image.width*image.height>40000000:
            raise ValueError()
        image.verify()
    return result,raw
