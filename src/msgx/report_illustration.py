"""用本地绘图元件解释报道中提到的技术对象。图为静态 PNG，文字由 HTML 排版。"""

from __future__ import annotations

import base64
import re
from html import escape
from io import BytesIO

from PIL import Image, ImageDraw


# 模型可指定这些对象。旧稿仅在同一句明确描述了对象间的变化或关系时做并置示意。
OBJECTS = {
    "browser": r"网页(?:端|版)?|浏览器",
    "phone": r"手机(?:\s*App)?|移动端|安卓手机",
    "editor": r"编辑器|(?<![a-z])IDE(?![a-z])|代码工作区",
    "chip": r"芯片|显卡|处理器|(?<![a-z])(?:CPU|GPU)(?![a-z])",
    "server": r"服务器|推理集群|服务端",
    "database": r"数据库|记忆库|旧库|新库",
    "cloud": r"云端|云服务|云模型",
    "chat": r"群消息|群聊|主会话|消息队列",
    "mesh": r"统一基础骨骼|骨骼|三维模型|3D\s*模型",
    "frames": r"序列帧|精灵图|八方向",
    "plan": r"需求拆解|任务单|任务清单",
    "agent": r"执行\s*Agent|执行助手|模型执行具体修改",
    "test": r"测试流程|运行测试|业务验收|人工验收",
    "model": r"推理模型|本地模型|云模型|语言模型|模型权重",
    "meter": r"用量|计费|配额|额度|速率上限",
    "files": r"工作树|项目文件|文件夹|代码仓库|文档库",
    "network": r"网关|反向连接|网络节点|局域网|路由器",
}
_ORDER = re.compile(r"随后|然后|再由|下一步交给")
_RELATION = re.compile(
    r"入口|替换|切换|接入|分开|分别|对比|不同|配对|渲染|部署|投射|迁移|共享|转成|导入|调度|分工"
)


def from_text(text):
    """用已经写进报道的同一句话作图注，不从共现推导因果或性能数值。"""
    for sentence in re.split(r"[。！？\n]+", text):
        sentence = sentence.strip()
        ordered = bool(_ORDER.search(sentence))
        if not (8 <= len(sentence) <= 160 and (ordered or _RELATION.search(sentence))):
            continue
        found = []
        for icon, pattern in OBJECTS.items():
            match = re.search(pattern, sentence, re.I)
            if match:
                found.append((match.start(), icon, match.group()))
        if 2 <= len(found) <= 3:
            subjects = [(icon, name) for _, icon, name in sorted(found)]
            return "process" if ordered else "compare", subjects, sentence
    return None


def from_items(mode, items, caption):
    if mode not in ("compare", "process") or not (2 <= len(items) <= 3) or not caption:
        return None
    subjects = []
    for icon, label in items:
        if icon not in OBJECTS or not label.strip():
            return None
        subjects.append((icon, label.strip()))
    return mode, subjects, caption


def short_label(label):
    """优先取模型写出的对象或完整短语，详细条件由图下的展开说明保留。"""
    if len(label) <= 42:
        return label
    prefix = re.match(r"(.{2,40}?)[：:，；。！？]", label)
    if prefix:
        return prefix[1].strip()
    return label[:39].rstrip() + "…"


_INK = "#203f46"
_FACE = "#e0f2e6"
_TEAL = "#69b8a9"
_SIDE = "#468c88"
_AMBER = "#edbb75"


def _object(canvas, x, icon):
    """每个对象有独立轮廓，共用基线和色标，避免用文字卡片代替插画。"""
    d = canvas

    def box(l, t, r, b, fill, radius=0, stroke=_INK):
        d.rounded_rectangle((x + l, t, x + r, b), radius, fill=fill, outline=stroke, width=3)

    def line(points, fill=_INK, width=3):
        d.line([(x + a, b) for a, b in points], fill=fill, width=width, joint="curve")

    def poly(points, fill):
        pts = [(x + a, b) for a, b in points]
        d.polygon(pts, fill=fill)
        d.line(pts + [pts[0]], fill=_INK, width=3, joint="curve")

    def oval(l, t, r, b, fill, stroke=_INK):
        d.ellipse((x + l, t, x + r, b), fill=fill, outline=stroke, width=3)

    d.ellipse((x - 101, 184, x + 106, 202), fill="#c5d8cf")
    if icon in ("browser", "editor"):
        box(-87, 48, 87, 155, _FACE, 8)
        box(-78, 58, 78, 142, "#254b50", 3)
        if icon == "browser":
            box(-77, 58, 77, 76, _TEAL, 2)
            for dx in (-65, -55, -45):
                oval(dx, 63, dx + 5, 68, _INK, _INK)
            box(-32, 63, 61, 70, _FACE, 3, _FACE)
            box(-65, 87, -25, 130, _TEAL, 3, _TEAL)
            for yy, end in ((91, 61), (105, 41), (119, 53)):
                line([(-14, yy), (end, yy)], _FACE, 5)
            poly([(-10, 155), (9, 155), (15, 178), (-15, 178)], _SIDE)
            box(-40, 177, 41, 183, _TEAL, 4)
        else:
            line([(-43, 63), (-43, 137)], _TEAL)
            for i, end in enumerate((42, 57, 28, 52, 35)):
                yy = 75 + i * 12
                line([(-35 + (i % 2) * 10, yy), (end, yy)], _AMBER if i == 2 else _FACE, 4)
            poly([(-87, 155), (87, 155), (108, 177), (100, 184), (-102, 184), (-109, 178)], _TEAL)
            line([(-27, 174), (29, 174)], _INK)
    elif icon == "phone":
        box(-38, 29, 40, 184, _INK, 13)
        box(-32, 35, 34, 176, _FACE, 9)
        box(-15, 37, 16, 43, _INK, 3)
        box(-25, 58, 27, 93, _TEAL, 5, _TEAL)
        for yy, end in ((107, 22), (117, 7), (133, 22), (144, 10)):
            line([(-22, yy), (end, yy)], _SIDE, 4)
        line([(-11, 167), (12, 167)], _INK, 3)
    elif icon == "chip":
        for offset in range(-42, 44, 12):
            line([(offset, 62), (offset, 43)], _SIDE, 5)
            line([(offset, 154), (offset, 177)], _SIDE, 5)
            line([(-59, 108 + offset), (-84, 108 + offset)], _SIDE, 5)
            line([(59, 108 + offset), (85, 108 + offset)], _SIDE, 5)
        box(-60, 54, 60, 164, _TEAL, 7)
        box(-44, 70, 44, 147, _INK, 3)
        for i in range(3):
            for j in range(2):
                box(-34 + i * 22, 82 + j * 27, -18 + i * 22, 102 + j * 27, _AMBER if i == 2 else _TEAL, 2)
    elif icon == "server":
        for y in (51, 93, 135):
            poly([(-77, y + 7), (-58, y - 4), (79, y - 4), (61, y + 7)], _FACE)
            poly([(61, y + 7), (79, y - 4), (79, y + 23), (61, y + 35)], _SIDE)
            box(-78, y + 7, 61, y + 35, _TEAL, 2)
            for yy in (y + 16, y + 24):
                line([(-62, yy), (4, yy)], _INK, 3)
            oval(39, y + 17, 47, y + 25, _AMBER)
    elif icon == "database":
        for y in (120, 85, 50):
            d.rectangle((x - 66, y + 13, x + 66, y + 50), fill=_TEAL, outline=_INK, width=3)
            oval(-66, y + 35, 66, y + 66, _TEAL)
            d.rectangle((x - 62, y + 15, x + 62, y + 49), fill=_TEAL)
            oval(-66, y, 66, y + 32, _FACE)
            line([(39, y + 38), (49, y + 35)], _INK)
    elif icon == "cloud":
        for dx, y, rr in ((-47, 115, 33), (-12, 88, 44), (27, 100, 38), (53, 120, 28)):
            oval(dx - rr, y - rr, dx + rr, y + rr, _TEAL)
        d.rounded_rectangle((x - 68, 107, x + 68, 146), 13, fill=_TEAL)
        line([(-35, 147), (39, 147)], _INK)
        line([(-21, 155), (-21, 177), (-51, 177)], _SIDE, 4)
        line([(21, 155), (21, 177), (50, 177)], _SIDE, 4)
        oval(-58, 172, -49, 181, _AMBER)
        oval(50, 172, 59, 181, _AMBER)
    elif icon == "chat":
        box(-42, 87, 82, 152, _AMBER, 13)
        poly([(41, 149), (66, 171), (64, 149)], _AMBER)
        box(-83, 45, 48, 123, _TEAL, 14)
        poly([(-59, 119), (-64, 145), (-31, 121)], _TEAL)
        for yy, end in ((65, 29), (80, 14), (95, 23)):
            line([(-64, yy), (end, yy)], _INK, 4)
    elif icon == "mesh":
        a, b, c, dot = (-65, 78), (0, 42), (65, 78), (0, 113)
        poly([a, b, c, dot], _FACE)
        poly([a, dot, (0, 184), (-65, 148)], _TEAL)
        poly([dot, c, (65, 148), (0, 184)], _SIDE)
        line([(-65, 78), (0, 184), (65, 78)], _INK, 2)
        for dx, yy in (a, b, c, dot, (0, 184), (-65, 148), (65, 148)):
            oval(dx - 4, yy - 4, dx + 4, yy + 4, _AMBER)
    elif icon == "model":
        for y in (120, 92, 64):
            poly([(-72, y), (0, y - 29), (72, y), (0, y + 30)], _TEAL if y != 64 else _FACE)
            poly([(-72, y), (0, y + 30), (0, y + 41), (-72, y + 11)], _SIDE)
            poly([(0, y + 30), (72, y), (72, y + 11), (0, y + 41)], _TEAL)
        for dx in (-28, 0, 28):
            oval(dx - 4, 60, dx + 4, 68, _AMBER)
    elif icon == "meter":
        oval(-72, 44, 72, 182, _TEAL)
        oval(-59, 57, 59, 170, _FACE)
        for a, b in [
            ((-49, 109), (-40, 109)),
            ((-36, 81), (-30, 88)),
            ((0, 68), (0, 79)),
            ((36, 81), (30, 88)),
            ((49, 109), (40, 109)),
        ]:
            line([a, b], _SIDE, 4)
        line([(-8, 130), (32, 91)], _INK, 5)
        oval(-8, 119, 8, 135, _AMBER)
    elif icon == "files":
        poly([(-78, 76), (-78, 54), (-20, 54), (-5, 71), (76, 71), (76, 167), (-78, 167)], _SIDE)
        box(-56, 67, 53, 148, _FACE, 4)
        line([(-42, 83), (32, 83)], _TEAL, 4)
        poly([(-77, 96), (83, 96), (66, 172), (-77, 172)], _TEAL)
        box(-54, 114, -5, 124, _AMBER, 3)
    elif icon == "network":
        for dx, y in ((-59, 65), (63, 68), (6, 163)):
            line([(0, 108), (dx, y)], _SIDE, 6)
            box(dx - 16, y - 12, dx + 16, y + 12, _FACE, 5)
        box(-30, 88, 30, 128, _TEAL, 7)
        for dx in (-13, 0, 13):
            oval(dx - 3, 104, dx + 3, 110, _AMBER)
    elif icon in ("plan", "test"):
        box(-55, 42, 55, 179, _TEAL, 8)
        box(-45, 57, 45, 169, _FACE, 3)
        box(-24, 35, 24, 56, _SIDE, 6)
        for yy in (81, 109, 137):
            if icon == "test":
                line([(-32, yy), (-25, yy + 7), (-12, yy - 8)], _SIDE, 4)
            else:
                oval(-32, yy - 5, -23, yy + 4, _AMBER)
            line([(-4, yy), (34, yy)], _INK, 4)
    elif icon == "agent":
        line([(0, 68), (0, 44)], _INK, 5)
        oval(-8, 33, 8, 49, _AMBER)
        box(-68, 66, 68, 148, _TEAL, 16)
        box(-54, 83, 54, 130, _INK, 9)
        for dx in (-25, 25):
            oval(dx - 6, 98, dx + 6, 110, _FACE, _FACE)
        box(-38, 149, 38, 173, _SIDE, 7)
        line([(-20, 160), (20, 160)], _FACE)
    else:  # frames：以连续变换的姿态表示序列帧。
        box(-92, 56, 92, 171, _FACE, 6)
        for i in range(6):
            cx = -59 + (i % 3) * 59
            cy = 83 + (i // 3) * 53
            box(cx - 24, cy - 21, cx + 24, cy + 22, _TEAL, 3)
            shift = (-6, 0, 6)[i % 3]
            oval(cx - 3 + shift, cy - 13, cx + 3 + shift, cy - 7, _AMBER)
            line([(cx + shift, cy - 6), (cx, cy + 4), (cx - 9 + shift, cy + 14)], _INK, 3)
            line([(cx, cy + 4), (cx + 10 - shift, cy + 12)], _INK, 3)


def measurements(series):
    """按已核对单位和零点的比例绘图，数值使用表内原始文字。"""
    width, row_height = 620, 54
    height = 20 + row_height * len(series)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#e5eee5"/>',
        '<g font-family="Segoe UI,Microsoft YaHei,sans-serif" font-size="19" fill="#203f46">',
    ]
    for i, (label, value, ratio) in enumerate(series):
        y = 29 + i * row_height
        parts.append(f'<text x="18" y="{y}">{escape(label)}</text>')
        parts.append(f'<text x="602" y="{y}" text-anchor="end" font-weight="bold">{escape(value)}</text>')
        parts.append(f'<rect x="18" y="{y + 8}" width="584" height="10" rx="3" fill="#c3d6cc"/>')
        parts.append(f'<rect x="18" y="{y + 8}" width="{584 * ratio:.2f}" height="10" rx="3" fill="#377d76"/>')
    parts.append("</g></svg>")
    return "data:image/svg+xml;base64," + base64.b64encode("".join(parts).encode("utf-8")).decode("ascii")


def png(mode, subjects):
    width, height = 272 * len(subjects) + 76, 224
    art = Image.new("RGB", (width, height), "#e5eee5")
    pen = ImageDraw.Draw(art)
    for x in range(12, width, 22):
        for y in range(13, height, 22):
            pen.point((x, y), fill="#b4ccc1")
    centers = [174 + i * 272 for i in range(len(subjects))]
    for left, right in zip(centers, centers[1:]):
        middle = (left + right) // 2
        if mode == "process":
            pen.line((left + 92, 110, right - 95, 110), fill=_SIDE, width=3)
            pen.polygon([(right - 96, 104), (right - 86, 110), (right - 96, 116)], fill=_SIDE)
        else:
            for y in range(45, 180, 10):
                pen.line((middle, y, middle, y + 3), fill="#9cb7aa", width=2)
    for center, (icon, _) in zip(centers, subjects):
        _object(pen, center, icon)
    out = BytesIO()
    art.save(out, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")
