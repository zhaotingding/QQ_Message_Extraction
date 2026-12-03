"""将模型编排的文章转换为离线技术报和供阅读、批注及上层摘要使用的正文。"""
from __future__ import annotations

import base64
import html
import logging
import math
import re
import tempfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
from itertools import chain
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps
from . import report_illustration


_LAYOUT_START = "\n交付一篇离线技术报的语义 HTML，只输出 <article> 内容。"
LAYOUT_RULE = _LAYOUT_START + f"""先按共同的技术问题归并材料，再决定版面。
用 <h1> 写能概括本期变化的总标题，用紧接的一段 <p> 写头条导语。
每条主线用 <section data-topic="简短栏名"><h2>对象和具体变化</h2><p><strong>一条最值得带走的事实（写明关键条件）</strong>，再展开细节。</p></section>。目录沿用标题，读者只看标题就应知道进展；首段补上决定性的数字、用法或限制。
涉及同一能力、工作流或约束的不同产品、版本和群反馈放进同一节。在节内用对照或小段写清差异。同一主题沿用同一个 data-topic。
先交代最有用的变化，再写它解决什么、怎么用或有哪些实测结果。周报和月报写变化过程，合并下层报告里重复出现的事件。
从材料选择能帮助理解的图表：有可比对象时用带 caption、th、td 的 table；有步骤或分支时用 figure、figcaption 和 ol 或 ul 的 li。
有直接相关且适合公开阅读的配图时，原样引用材料里的【配图 #编号】，写成 <figure><img data-image="编号"><figcaption>这张图说明什么</figcaption></figure>。
每条主线单独选图。有合适原图就引用；其余主线若有可画的流程、入口差异或技术分工，各给一幅不同的本地技术示意图。使用 <figure data-illustration="compare"><figcaption>读者从这组对象能看出什么</figcaption><ul><li data-icon="browser">网页入口及实际变化</li><li data-icon="phone">手机入口及实际变化</li></ul></figure>。并置用 compare，有明确流程用 process。选 2～3 个材料中的实际对象，标签写具体产品、动作或条件；支持 {"、".join(report_illustration.OBJECTS)}。已经有表格时，示意图应补充不同信息。没有值得画的关系时留给正文。
图片编号、数值、单位和引用地址都取自材料。不用网络图片、脚本或样式。材料里的原始出处可用超链接。导图由各主线自动生成。
正文、导语、图注和单元格都计入篇幅；优先保留有价值的细节，同一事实写一次。"""

IMAGE_REF = re.compile(r"^【配图 #([1-9][0-9]{0,17})】", re.M)

DENSITY_RULE = """
导语用一两句指出本期最大的变化。每节第一段直接交代结果。解释条件或争议的文字贴着对应的图表。
同口径的多个对象用表对读，表承担具体值和单位，正文解释差异；有先后依赖用步骤图，同时存在的选择用分支图。
若表的一列有至少两个来自材料、同指标同单位的非负实测值，可在 table 上用 data-bars="2" 指定列号（从 1 开始）。
保留输入条件和单位，版本号、日期、不同任务或量纲的数字只作文字。专题标签用简短名词，标题写结论，避免目录与正文反复说同一句。"""

@dataclass(frozen=True)
class PeriodLayout:
    label: str
    minimum: int
    maximum: int
    briefs: str
    pictures: int
    focus: str


PERIOD_LAYOUTS = {
    "daily": PeriodLayout("日报", 1, 2, "今日简讯", 2, "按当天新增价值排序，头条写具体变化、必要条件和一项有用的观察"),
    "weekly": PeriodLayout("周报", 3, 4, "本周简讯", 5, "把一周持续推进的同一件事串起来，点出起点、本周转折与当前结果"),
    "monthly": PeriodLayout("月报", 4, 5, "本月简讯", 6, "选择跨周仍有影响的变化，写清月初到月末的演进、结果及仍待解决的问题"),
}
_BRIEF_TITLES = {rule.briefs for rule in PERIOD_LAYOUTS.values()} | {"技术简讯", "简讯"}


def period_news_rule(kind):
    rule = PERIOD_LAYOUTS[kind]
    return (f"\n{rule.label}通常选 {rule.minimum}～{rule.maximum} 个主线主题，最多 {rule.maximum} 个。"
            f"{rule.focus}。材料少时可以少选。主线内能解释不同变化的报道分段写，按重要性分配现有篇幅。"
            f'\n其余有独立价值的消息放在末尾 <section data-topic="{rule.briefs}"><h2>{rule.briefs}</h2>，'
            "每则用一个 <p><strong>短题。</strong>新进展及必要条件。</p>，通常一两句，重复信息直接合并。没有简讯可省略此栏。"
            f"\n本期最多使用 {rule.pictures} 张紧贴主线的图片。优先使用合适的本期原图，图注说明读者应看哪里。"
            "全文按设定上限取舍，可以提前收笔。头版突出新闻，省略素材数量分布、内部编号、原话索引、账单和重复的核验说明。")


def notes_prompt(system):
    # 从固定的版式起始句拆出成稿指令。旧快照按旧版同样的字节生成分块签名，可继续原响应。
    base, start, layout = system.rpartition(_LAYOUT_START)
    if not start:
        return system
    note = "\n本步只写紧凑的主题笔记，保留资料中的数字、出处和配图编号，供最后合版。"
    if "\n日报" in layout:
        note += "\n保留本批每项有独立新意的当日进展和简讯素材，把重复转述合并，保留对象、日期和关键结果。"
    elif "\n周报通常选" in layout or "\n月报通常选" in layout:
        note += "\n保留本批有后续变化的事项和简讯素材，跨期重复的事件只记录进展。"
    return base + note


def source_links(blocks):
    """只把材料中实际出现的网页地址提供给版面，剥离 Markdown 链接的外层括号。"""
    links = set()
    for text, _ in blocks:
        for match in re.finditer(r"""https?://[^\s<>"'【】（），。；]+""", text):
            url = match.group().rstrip(".,;!?")
            while url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1]
            try:
                address = urlsplit(url)
                if address.hostname and address.username is None:
                    links.add(url)
            except ValueError:
                continue
    return links


@dataclass
class Element:
    tag: str
    value: str = ""
    children: list = field(default_factory=list)

    def text(self) -> str:
        return re.sub(r"\s+", " ", "".join(c if isinstance(c, str) else c.text() for c in self.children))

    def descendants(self, *tags):
        for child in self.children:
            if isinstance(child, Element):
                if child.tag in tags:
                    yield child
                else:
                    yield from child.descendants(*tags)


class ArticleParser(HTMLParser):
    """只取编辑所需的结构与文字，输出时重新构造元素和属性。"""
    containers = {"html", "body", "main", "article", "header", "section", "div", "h1", "h2", "h3",
                  "p", "strong", "em", "a", "ul", "ol", "li", "table", "thead", "tbody", "tfoot",
                  "caption", "tr", "th", "td", "figure", "figcaption", "blockquote"}
    discard = {"head", "script", "style", "iframe", "svg", "math", "template", "object", "noscript"}

    def __init__(self):
        super().__init__()
        self.root = Element("root")
        self.stack = [self.root]
        self.hidden = []

    def _close_optional(self, tags, stop):
        for index in range(len(self.stack) - 1, 0, -1):
            tag = self.stack[index].tag
            if tag in stop:
                break
            if tag in tags:
                del self.stack[index:]
                break

    def handle_starttag(self, tag, attrs):
        if tag in self.discard:
            self.hidden.append(tag)
        if self.hidden:
            return
        values = dict(attrs)
        if tag == "br":
            self.stack[-1].children.append(" ")
        elif tag == "img":
            self.stack[-1].children.append(Element(tag, values.get("data-image") or ""))
        elif tag in self.containers:
            # HTML 允许省略段落、列表项和单元格的结束标记。分栏和换行仍须保留。
            if tag in {"p", "section", "div", "h1", "h2", "h3", "ul", "ol", "table", "figure", "blockquote"}:
                self._close_optional({"p"}, {"article", "section", "div", "td", "th", "li"})
            if tag in {"td", "th"}:
                self._close_optional({"td", "th"}, {"tr", "table"})
            elif tag == "tr":
                self._close_optional({"tr"}, {"table"})
            elif tag == "li":
                self._close_optional({"li"}, {"ol", "ul"})
            if len(self.stack) >= 64:
                raise ValueError("报告 HTML 嵌套过深")
            elem = Element(tag)
            if tag == "section":
                elem.value = (values.get("data-topic") or "").strip()
            elif tag == "figure":
                elem.value = values.get("data-illustration") or ""
            elif tag == "li":
                elem.value = values.get("data-icon") or ""
            elif tag == "a":
                elem.value = (values.get("href") or "").strip()
            elif tag == "table":
                elem.value = (values.get("data-bars") or "").strip()
            self.stack[-1].children.append(elem)
            self.stack.append(elem)

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not self.hidden:
            self.stack[-1].children.append(data)


@dataclass
class Block:
    text: str
    html: str
    visual: str = ""
    caption: str = ""
    image_id: int = 0
    scene: tuple | None = None
    measurements: tuple | None = None


@dataclass
class Story:
    title: str
    topic: str = ""
    blocks: list[Block] = field(default_factory=list)
    title_new: bool = False


@dataclass
class Edition:
    title: str
    intro: list[Block] = field(default_factory=list)
    stories: list[Story] = field(default_factory=list)
    content: str = ""


def _subhead(title):
    return Block(title, f"<h3>{html.escape(title)}</h3>")


def _inline(elem, sources):
    text, markup = [], []
    for child in elem.children:
        if isinstance(child, str):
            text.append(child)
            markup.append(html.escape(child))
            continue
        part = _inline(child, sources)
        label, fragment = part.text, part.html
        if child.tag in ("strong", "em"):
            fragment = f"<{child.tag}>{fragment}</{child.tag}>"
        elif child.tag == "a" and child.value.startswith(("https://", "http://")) and child.value in sources:
            fragment = f'<a href="{html.escape(child.value, quote=True)}" rel="noreferrer">{fragment}</a>'
            if child.value != label:
                label += " " + child.value
        text.append(label)
        markup.append(fragment)
    return Block(re.sub(r"\s+", " ", "".join(text)), "".join(markup))


def image_data(path, media_root):
    """仅嵌入已纳入材料的本地栅格图，缩小并重新编码，报告可单文件带走。"""
    if not path or not media_root:
        return ""
    try:
        candidate = Path(path)
        if candidate.drive.startswith("\\\\") or Path(media_root).drive.startswith("\\\\"):
            return ""
        local = candidate.resolve()
        if local.drive.startswith("\\\\") or not local.is_relative_to(Path(media_root).resolve()):
            return ""
        with Image.open(local, formats=("JPEG", "PNG", "GIF", "WEBP", "BMP")) as original:
            if original.width * original.height > 32_000_000:
                return ""
            original.thumbnail((1000, 750))
            picture = ImageOps.exif_transpose(original).convert("RGB")
            data = BytesIO()
            picture.save(data, format="JPEG", quality=86)
        return "data:image/jpeg;base64," + base64.b64encode(data.getvalue()).decode("ascii")
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""


def comparison_block(caption, rows, bar_column=""):
    """表中保留原数值；只对作者指定且能共用零点、单位的数值列绘条。"""
    ratios = {}
    if re.fullmatch(r"[1-9]\d?", str(bar_column)):
        col = int(bar_column) - 1
        numbers, units = {}, set()
        for i, row in enumerate(rows):
            if col >= len(row):
                break
            if row[col][0] == "th":
                if re.search(r"版本|日期|编号|型号|\b(?:version|date|id)\b", row[col][1].text, re.I):
                    break
                continue
            match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([^\d\s.,~～—–+-]*)", row[col][1].text.strip())
            if not match:
                break
            value = float(match[1])
            if not math.isfinite(value):
                break
            numbers[i] = value
            units.add(match[2])
        else:
            if len(set(numbers.values())) > 1 and len(units) == 1:
                maximum = max(numbers.values())
                scale = 100 if units == {"%"} and maximum <= 100 else maximum
                ratios = {(i, col): v / scale for i, v in numbers.items()}
    lines, markup = [], []
    for i, row in enumerate(rows):
        cells = []
        for j, (tag, part) in enumerate(row):
            ink = part.html
            if (i, j) in ratios:
                ink += f'<span class="bar-track" aria-hidden="true"><i style="width:{ratios[i, j]:.2%}"></i></span>'
            cells.append(f"<{tag}>{ink}</{tag}>")
        lines.append(" ｜ ".join(part.text.strip() for _, part in row))
        markup.append("<tr>" + "".join(cells) + "</tr>")
    head = f"<caption>{html.escape(caption)}</caption>" if caption else ""
    measurements = []
    metric = ""
    if caption and 2 <= len(ratios) <= 6 and rows[0][col][0] == "th":
        metric = rows[0][col][1].text.strip()
        for (i, j), ratio in ratios.items():
            # 小型实测图把对象和条件一同列在条上。说明列太长时沿用完整表格。
            label = " · ".join(cell.text.strip() for k, (_, cell) in enumerate(rows[i]) if k != j and cell.text.strip())
            if not j or not label or sum(1 if ch.isascii() else 2 for ch in label) > 56:
                measurements = []
                break
            measurements.append((label, rows[i][j][1].text, ratio))
    return Block("\n".join(filter(None, [caption, *lines])),
                 f'<div class="comparison"><table>{head}{"".join(markup)}</table></div>', "对照表", caption,
                 measurements=(metric, measurements) if metric and measurements else None)


def _body_block(elem, sources):
    if elem.tag == "table":
        caption = next((c.text().strip() for c in elem.descendants("caption")), "")
        rows = []
        for tr in elem.descendants("tr"):
            cells = list(tr.descendants("th", "td"))
            if cells:
                rows.append([(c.tag, _inline(c, sources)) for c in cells])
        if rows:
            return comparison_block(caption, rows, elem.value)
    if elem.tag in ("figure", "ul", "ol"):
        caption = next((c.text().strip() for c in elem.descendants("figcaption")), "")
        pic = next(elem.descendants("img"), None)
        ident = int(pic.value) if pic and re.fullmatch(r"[1-9][0-9]{0,17}", pic.value) else 0
        listing = elem if elem.tag in ("ul", "ol") else next(elem.descendants("ul", "ol"), None)
        if listing:
            nodes = list(listing.descendants("li"))
            items = [_inline(li, sources) for li in nodes]
            if items:
                steps = [f"{i}. {p.text.strip()}" if listing.tag == "ol" else f"• {p.text.strip()}" for i, p in enumerate(items, 1)]
                group = "".join(f"<li>{p.html}</li>" for p in items)
                head = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
                css = ' class="diagram"' if elem.tag == "figure" else ""
                return Block("\n".join(filter(None, [caption, *steps])),
                             f"<figure{css}>{head}<{listing.tag}>{group}</{listing.tag}></figure>",
                             ("步骤图" if listing.tag == "ol" else "分支图") if css else "", caption, ident,
                             report_illustration.from_items(elem.value, [
                                 (li.value, next(li.descendants("strong"), li).text()) for li in nodes
                             ], caption))
        if ident:
            return Block(caption, f"<p>{html.escape(caption)}</p>" if caption else "", caption=caption, image_id=ident)
    part = _inline(elem, sources)
    tag = "h3" if elem.tag == "h3" else "p"
    return Block(part.text.strip(), f"<{tag}>{part.html.strip()}</{tag}>")


def _flow(elem, topic=""):
    for child in elem.children:
        if isinstance(child, str):
            if child.strip():
                yield topic, Element("p", children=[child])
        elif child.tag in {"article", "div", "main", "body", "html", "header", "section"}:
            child_topic = child.value if child.tag == "section" and child.value else topic
            yield from _flow(child, child_topic)
        else:
            yield topic, child


def _picture_terms(text):
    text = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+", " ", text, flags=re.I)
    terms = re.findall(r"[a-z][a-z0-9_-]{2,}(?:\.[a-z0-9]+)*|\d+\.\d+(?:\.\d+)*|[\u3400-\u9fff]{4,18}", text.casefold())
    return set(terms) - {"the", "and", "for", "with", "from", "this", "http", "https", "www", "com",
                         "api", "app", "pro", "max", "json", "token", "tokens", "图片显示", "这张图片",
                         "assistant", "settings", "windows", "android", "official", "dashboard", "version"}


def _picture_weight(term):
    if re.fullmatch(r"\d+\.\d{2,}|\d+\.\d+\.\d+", term):
        return 8  # 价格、精确测量或完整版本比供应商名更能确定同一件事。
    if term[0].isdigit():
        return 1
    if re.search(r"[a-z].*\d", term) or len(term) >= 8:
        return 4
    return 1


def picture_matches(passages, candidates):
    """同一段至少有两条相同线索，其中要有具体产品、数值或原句，通用名称不足以配图。"""
    indexed = [_picture_terms(text) for text in passages]
    matches = []
    for ident, caption in candidates.items():
        words = _picture_terms(caption)
        for index, passage in enumerate(indexed):
            common = words & passage
            if len(common) < 2 or not any(word[0].isalpha() for word in common):
                continue
            weights = [_picture_weight(word) for word in common]
            if max(weights) >= 4:
                matches.append((max(weights) * 10 + sum(weights), index, ident))
    return sorted(matches, key=lambda match: -match[0])


def picture_caption(text, description):
    # 优先用正文中说清共同线索的那一句，避免标签堆砌或照抄整屏 OCR。
    terms = _picture_terms(text) & _picture_terms(description)
    clauses = [s.strip() for s in re.split(r"[。！？；;，：\n]", text) if 6 <= len(s.strip()) <= 90]
    for _, position, _ in picture_matches(clauses, {0: description}):
        return clauses[position].rstrip("，,") + "。"
    ordered = sorted(terms, key=lambda word: (-_picture_weight(word), -len(word), word))
    labels = []
    for word in ordered[:3]:
        match = re.search(re.escape(word), text, re.I)
        labels.append(match.group() if match else word)
    return "当期材料图 · " + " / ".join(labels)


def illustration_block(scene, original=None):
    mode, subjects, caption = scene
    image = report_illustration.png(mode, subjects)
    short = [report_illustration.short_label(label) for _, label in subjects]
    labels = "".join(f"<span>{html.escape(label)}</span>" for label in short)
    alt = html.escape("、".join(short), quote=True)
    details = ""
    full = [label for _, label in subjects]
    if original:
        # 显式 HTML 图可在 strong 短标签后继续写条件，直接保留原来已清洗的列表和链接。
        full = [re.sub(r"^(?:\d+\.|•)\s*", "", line) for line in original.text.splitlines()[1:]]
    if full != short:
        listing = re.search(r"<(ol|ul)>.*?</\1>", original.html, re.S) if original else None
        items = listing[0] if listing else "<ul>" + "".join(f"<li>{html.escape(s)}</li>" for s in full) + "</ul>"
        details = '<details class="illustration-notes"><summary>展开图解说明</summary>' + items + "</details>"
    markup = (f'<figure class="report-illustration"><img src="{image}" alt="{alt}">'
              f'<div class="illustration-labels" style="--objects:{len(subjects)}">{labels}</div>'
              f'<figcaption><b>技术示意图</b>　{html.escape(caption)}</figcaption>{details}</figure>')
    # 本地从正文取材画图时，数据库正文沿用原句，避免周报与主题报再读一遍相同的文字。
    return Block(original.text if original else "", markup, "示意图", caption, scene=scene)


def illustrate_stories(stories, remaining):
    """按主线补图。先用作者的图意，再从本节已有的关系句取材，避免重复同一张图。"""
    seen = {(b.scene[0], tuple(b.scene[1])) for story in stories for b in story.blocks
            if b.visual == "示意图" and b.scene}
    for story in stories:
        if remaining <= 0:
            break
        if any(block.visual in ("配图", "示意图", "数据图") for block in story.blocks):
            continue
        specified = [(i, b.scene) for i, b in enumerate(story.blocks) if b.scene]
        measured = next((b for b in story.blocks if b.measurements), None)
        if measured and not specified:
            metric, series = measured.measurements
            image = report_illustration.measurements(series)
            alt = "；".join(f"{label}：{value}" for label, value, _ in series)
            caption = measured.caption
            if metric.removeprefix("约").strip().casefold() not in caption.casefold():
                caption += " · " + metric
            opened = " open" if "revision-new" in measured.html or "updated-visual" in measured.html else ""
            measured.html = (f'<figure class="measurement-chart"><figcaption>{html.escape(caption)}</figcaption>'
                             f'<img src="{image}" alt="{html.escape(alt, quote=True)}">'
                             f'<details{opened}><summary>测量条件与原始数据</summary>{measured.html}</details></figure>')
            measured.visual = "数据图"
            remaining -= 1
            continue
        inferred = ((i, report_illustration.from_text(b.text)) for i, b in enumerate(story.blocks)
                    if b.html.startswith("<p>") and not b.image_id)
        for index, scene in chain(specified, inferred):
            if not scene:
                continue
            mode, subjects, _ = scene
            signature = (mode, tuple(subjects))
            if signature in seen:
                continue
            seen.add(signature)
            block = story.blocks[index]
            if block.scene:
                story.blocks[index] = illustration_block(scene, block)
            else:
                story.blocks.insert(index + 1, illustration_block(scene))
            remaining -= 1
            break
    return remaining


def _place_pictures(stories, intro, minor, limit, load_image, candidates, *, draw_scene=True):
    """先让不同主线各有合适的原图或示意图，剩余额度再用于补充原图。"""
    lead = Story("", blocks=intro)
    primary = stories or [lead]
    used, unavailable, embedded = set(), set(), set()

    def photo(ident, caption):
        if ident in used or ident in unavailable or len(used) >= limit:
            return None
        data = load_image(ident)
        if not data or data in embedded:
            unavailable.add(ident)
            return None
        used.add(ident)
        embedded.add(data)
        caption = caption or "材料配图"
        alt = html.escape(caption, quote=True)
        return Block(f"【配图 #{ident}】{caption}",
                     f'<figure class="report-photo"><img src="{data}" alt="{alt}">'
                     f'<figcaption>{html.escape(caption)}</figcaption></figure>', "配图", caption, image_id=ident)

    # 模型在本期材料里点名的图片优先。所有图片都经调用方复核日期、逐图勾选和本机路径。
    pictured = set()
    def place_explicit(entries, *, first_only=False):
        for story in entries:
            for index, block in enumerate(story.blocks):
                if not block.image_id:
                    continue
                image = photo(block.image_id, block.caption)
                if image:
                    story.blocks[index] = image
                    pictured.add(id(story))
                    if first_only:
                        break
    place_explicit(primary, first_only=True)
    if candidates and len(used) < limit:
        paragraphs = [(s, b) for s in primary for b in s.blocks if b.html.startswith("<p>") and b.text and not b.image_id]
        for _, position, ident in picture_matches([b.text for _, b in paragraphs], candidates):
            story, block = paragraphs[position]
            if id(story) in pictured:
                continue
            image = photo(ident, picture_caption(block.text, candidates[ident]))
            if image:
                story.blocks.insert(story.blocks.index(block) + 1, image)
                pictured.add(id(story))
            if len(used) == limit:
                break
    if draw_scene:
        limit = len(used) + illustrate_stories(primary, limit - len(used))
    place_explicit([*stories, lead, *minor])


def _brief_block(title, blocks):
    """阅读页短读，较长原文和原有格式留在同一则简讯中。"""
    text = "\n\n".join(filter(None, [title, *(b.text for b in blocks)]))
    body = "".join(b.html for b in blocks)
    if title:
        if not blocks:
            return _subhead(title)
        short_text = html.escape(title)
    elif len(blocks) == 1 and len(text) > 100 and body.startswith("<p>") and body.endswith("</p>"):
        inline = body[3:-4]
        # 从安全的现有标记里分开短题或完整首句，链接等复杂内容仍保留原排版。
        split = re.fullmatch(r"(<strong>.+?</strong>\s*[^<>。！？]{2,55}[。！？])(.+)", inline, re.S)
        if split is None:
            split = re.fullmatch(r"(<strong>.+?</strong>)(\s*.+)", inline, re.S)
        if split is None:
            split = re.fullmatch(r"([^<>]{6,90}?[。！？])(.+)", inline, re.S)
        if not split:
            return blocks[0]
        short_text, rest = split.groups()
        body = f"<p>{rest.lstrip()}</p>"
    else:
        return blocks[0]
    if title and len(blocks) == 1 and body.startswith("<p>") and body.endswith("</p>") and len(text) <= 100:
        return Block(text, f"<p><strong>{short_text}</strong>　{body[3:-4]}</p>")
    return Block(text, f'<details class="news-brief"><summary>{short_text}</summary>{body}</details>')


def _period_stories(stories, rule, intro, load_image, candidates):
    """按周期把精度留给主线；溢出主题也可在简讯中展开阅读。"""
    main, minor = [], []
    for story in stories:
        if story.title not in _BRIEF_TITLES and story.topic not in _BRIEF_TITLES and len(main) < rule.maximum:
            main.append(story)
        else:
            minor.append(story)
    _place_pictures(main, intro, minor, rule.pictures, load_image, candidates)
    briefs = Story(rule.briefs)
    for story in minor:
        if story.title in _BRIEF_TITLES or story.topic in _BRIEF_TITLES:
            briefs.blocks.extend(_brief_block("", [b]) for b in story.blocks)
        else:
            briefs.blocks.append(_brief_block(story.title, story.blocks))
    if briefs.blocks:
        main.append(briefs)
    return main


def prepare(source, fallback_title, render_markdown, sources, load_image, *, period=None, daily=False, photos=None):
    if period is None:
        period = "daily" if daily else next((k for k, rule in PERIOD_LAYOUTS.items() if rule.label == fallback_title), None)
    rule = PERIOD_LAYOUTS.get(period)
    daily = period == "daily"
    issue = Edition(fallback_title)
    groups = {}
    blocks = issue.intro

    def section(topic, title):
        key = re.sub(r"\s+", "", topic or title).casefold()
        if key not in groups:
            story = Story(title, topic)
            groups[key] = story
            issue.stories.append(story)
        elif groups[key].title != title:
            groups[key].blocks.append(_subhead(title))
        return groups[key].blocks

    raw = re.sub(r"\A```(?:html)?\s*\n(.*)\n```\Z", r"\1", source.strip(), flags=re.I | re.S)
    semantic = re.match(r"<(?:!doctype\s+html|html\b|body\b|article\b|h1\b|main\b|header\b|section\b|div\b)", raw, re.I)
    if semantic:
        parser = ArticleParser()
        parser.feed(raw)
        parser.close()
        for topic, elem in _flow(parser.root):
            if elem.tag == "h1" and elem.text().strip():
                issue.title = elem.text().strip()
            elif elem.tag == "h2" and elem.text().strip():
                title = elem.text().strip()
                # 模型偶尔返回过百字、以破碎问号结尾的节题。沿用同稿短栏名，保留全部报道。
                damaged = "\ufffd" in title or (len(title) > 96 and title.endswith(("??", "？？")))
                if daily and damaged and 0 < len(topic) <= 40:
                    title = topic
                blocks = section(topic, title)
            else:
                block = _body_block(elem, sources)
                if block.text or block.image_id:
                    blocks.append(block)
        if not (issue.intro or any(s.blocks for s in issue.stories)):
            raise ValueError("模型返回的 HTML 缺少可读正文")
    else:
        # 旧快照、自定义 Markdown 和普通文本继续原样入库，出版时同样提供主线导航。
        pending = []
        for line in [*source.splitlines(), ""]:
            image_ref = IMAGE_REF.match(line.strip()) if rule else None
            if image_ref:
                if pending:
                    paragraph = "\n".join(pending)
                    blocks.append(Block(paragraph, render_markdown(paragraph)))
                    pending.clear()
                caption = line.strip()[image_ref.end():].strip()
                blocks.append(Block(caption, f"<p>{html.escape(caption)}</p>" if caption else "",
                                    caption=caption, image_id=int(image_ref[1])))
                continue
            head = re.fullmatch(r"(?:##\s+(.+)|\*\*(.+?)\*\*[:：]?)", line.strip())
            if not line.strip() or head or line.startswith("# "):
                if pending:
                    paragraph = "\n".join(pending)
                    blocks.append(Block(paragraph, render_markdown(paragraph)))
                    pending.clear()
                if head:
                    blocks = section("", head.group(1) or head.group(2))
                elif line.startswith("# "):
                    issue.title = line[2:].strip()
            else:
                pending.append(line)

    regrouped = False
    if rule:
        former_titles = [s.title for s in issue.stories]
        issue.stories = _period_stories(issue.stories, rule, issue.intro, load_image, photos or {})
        regrouped = former_titles != [s.title for s in issue.stories]
    else:
        _place_pictures(issue.stories, issue.intro, [], 4, load_image, {}, draw_scene=False)
        if len(issue.stories) > 4:
            briefs = Story("技术简讯")
            for extra in issue.stories[3:]:
                briefs.blocks.extend([_subhead(extra.title), *extra.blocks])
            issue.stories[3:] = [briefs]
    all_blocks = [*issue.intro, *(b for s in issue.stories for b in s.blocks)]
    if semantic and not any(b.text for b in all_blocks):
        raise ValueError("模型返回的 HTML 缺少可读正文和可用配图")
    new_photo = any(b.visual == "配图" and f"【配图 #{b.image_id}】" not in source for b in all_blocks)
    if semantic or regrouped or new_photo:
        parts = ["# " + issue.title, *(b.text for b in issue.intro if b.text)]
        for story in issue.stories:
            parts.extend(["## " + story.title, *(b.text for b in story.blocks if b.text)])
        issue.content = "\n\n".join(parts)
    else:
        issue.content = source
    return issue


STYLE = """
*{box-sizing:border-box}html{scroll-behavior:smooth;color-scheme:light dark}
:root{--paper:#faf8f1;--ink:#202821;--muted:#526052;--rule:#b8c4b4;--accent:#185741;--wash:#e9efe4}
body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.7 "Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1340px;margin:0 auto;padding:clamp(16px,2.6vw,36px)}
.mast{display:flex;align-items:baseline;justify-content:space-between;gap:1em;border-block:4px double var(--ink);
 padding:.35em 0;font-weight:700;color:var(--accent)}.mast time{font-weight:500;font-variant-numeric:tabular-nums}
h1,h2,h3{font-family:Georgia,"Noto Serif CJK SC","Songti SC",SimSun,serif;line-height:1.3;text-wrap:balance}
h1{font-size:clamp(28px,3.3vw,43px);margin:.38em 0 .18em;letter-spacing:-.025em}
h2{font-size:clamp(21px,2vw,28px);margin:.45em 0}h3{font-size:1.12em}
.meta,figcaption{color:var(--muted);font-size:.88em}.meta{margin-bottom:1.4em}
.lead{font-size:clamp(17px,1.5vw,20px);max-width:62em}.lead p{margin:.42em 0}
p{margin:.6em 0 1em}a{color:var(--accent);text-underline-offset:.2em;overflow-wrap:anywhere}a:focus-visible{outline:3px solid currentColor;outline-offset:3px}
.map{display:grid;grid-template-columns:max-content minmax(0,1fr);align-items:center;
 padding:12px clamp(12px,2vw,22px);margin:.9em 0 1.25em;background:var(--wash)}
.map h2{font-family:inherit;font-size:1em;margin:0;padding:.35em .7em;background:var(--accent);color:var(--paper)}
.map ul{list-style:none;margin:0 0 0 1em;padding:0 0 0 1.2em;border-left:2px solid var(--accent);display:grid;gap:.7em;position:relative}
.map ul:before{content:"";position:absolute;top:50%;left:-1.1em;width:1.1em;border-top:2px solid var(--accent)}
.map li{position:relative}.map li:before{content:"";position:absolute;left:-1.2em;top:50%;width:.9em;border-top:1px solid var(--accent)}
.map a{font-weight:650;text-decoration:none}.map a:hover{text-decoration:underline}.map .topic{color:var(--muted);font-size:.84em;margin-right:.7em}
.map .topic{display:block}.map a{display:block;line-height:1.45}
.map .evidence-links{display:flex;gap:.8em;flex-wrap:wrap}.map .evidence-links a{font-size:.82em;font-weight:500;text-decoration:underline}
.visual-block{min-width:0;scroll-margin-top:.75em}
@media(min-width:880px){.map ul{grid-template-columns:repeat(2,minmax(0,1fr));column-gap:1.8em}.map li:before{width:.65em;left:-.9em}}
.stories>.story+.story{margin-top:1.4em}
.story{display:flow-root;min-width:0;scroll-margin-top:1em;border-top:2px solid var(--ink);overflow-wrap:anywhere}
/* 旧稿已将段落与紧随的图表包在一起。让正文沿原顺序流动，图表的高度不再锁住一整行。 */
.evidence-pair{display:contents}
@media screen and (min-width:60rem){
 .story{columns:28rem 2;column-gap:2.2rem;column-rule:1px solid var(--rule)}
 .story>h2,.story>:is(.comparison,.diagram),.story .visual-block:has(.comparison,.diagram){column-span:all}
 .story h3{break-after:avoid-column}
 .story>figure:has(img),.story .visual-block:has(img){break-inside:avoid-column}
 .story p{orphans:2;widows:2;margin-top:0}
 /* 孤立的说明段随通栏图表阅读，短短几行也不必在句中换栏。 */
 .story>h2+p:last-child,.story>h2+p:has(+ :is(.comparison,.diagram)),
 .story>:is(.comparison,.diagram)+p:last-child,
 .story>h2+.evidence-pair:has(.comparison,.diagram)>p,
 .story>.evidence-pair:has(.comparison,.diagram)+p:last-child{column-span:all}
 .story>h2+.evidence-pair:has(.comparison,.diagram)>p{margin-bottom:.3em}
 .story .visual-block:has(.measurement-chart details:not([open])),
 .story>h2+.evidence-pair:has(.measurement-chart details:not([open]))>p{column-span:none}
}
.bar-track{display:block;width:100%;min-width:3em;height:4px;background:var(--rule);margin:.25em 0}.bar-track i{display:block;height:100%;background:var(--accent)}
.revision-new{color:var(--accent);font-weight:650;text-decoration:underline;text-decoration-style:dotted;text-underline-offset:.22em}
.updated-visual{border-inline-start:3px solid var(--accent);padding-inline-start:.7em}
figure,.comparison{margin:1.1em 0 1.4em}figure img{display:block;width:auto;max-width:100%;max-height:540px;object-fit:contain;border:1px solid var(--rule)}
.story :is(.comparison,.diagram){margin-block:.6em 1em}
.report-photo img{max-height:350px;margin-inline:auto}.report-illustration{max-width:50em}
.report-illustration img{display:block;width:100%;max-height:240px;object-fit:contain;background:#e5eee5}
.illustration-labels{display:grid;grid-template-columns:repeat(var(--objects),minmax(0,1fr));text-align:center;background:var(--wash);gap:.25em;padding:.38em .25em;font-size:.9em}
.report-illustration figcaption b{color:var(--accent)}
.illustration-notes{font-size:.92em}.illustration-notes summary{cursor:pointer;color:var(--accent)}
.illustration-notes :is(ol,ul){margin:.35em 0 .6em;padding-inline-start:1.45em}
.measurement-chart img{width:100%;max-width:44rem;height:auto;margin:.45em 0}
.measurement-chart figcaption{font-weight:700;color:var(--accent)}
.measurement-chart summary{cursor:pointer;color:var(--muted);font-size:.9em}
figcaption{margin:.35em 0}.diagram{border-block:1px solid var(--rule);padding:.5em 0}
.diagram figcaption,caption{font-weight:700;color:var(--accent);text-align:left}
.diagram :is(ol,ul){display:flex;flex-wrap:wrap;gap:.65em;list-style:none;padding:0;margin:.55em 0}
.diagram li{flex:1 1 8em;padding:.5em .7em;background:var(--wash);border-left:3px solid var(--accent)}
.diagram ol{counter-reset:step}.diagram ol li{counter-increment:step}.diagram ol li:before{content:counter(step) ". ";color:var(--accent);font-weight:bold}
.comparison{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:.95em}caption{padding:0 0 .4em}
td,th{text-align:left;vertical-align:top;padding:.48em .65em;border-bottom:1px solid var(--rule)}
.comparison tr>:first-child{overflow-wrap:normal}
th{background:var(--wash);color:var(--accent)}blockquote,.ref{border-left:3px solid var(--rule);padding-left:1em;color:var(--muted)}
.daily-edition .lead{margin-bottom:.7em}
.daily-edition .map{padding:.55em 1em;margin:.85em 0}
.daily-edition .map ul{gap:.35em 1em}
.daily-edition .map .briefs-jump{font-size:.88em;text-decoration:underline}
.daily-edition .story p>strong:first-child,.daily-briefs strong{color:var(--accent)}
.daily-edition .comparison td:has(.bar-track){min-width:5em}
.daily-edition .bar-track{height:6px}
.daily-briefs{border-top:2px solid var(--ink);margin-top:1.25em;scroll-margin-top:1em;overflow-wrap:anywhere}
.briefs-body{columns:2 24em;column-gap:2em}
.briefs-body :is(p,li,figure,.comparison){break-inside:avoid}
.briefs-body h3{break-after:avoid}
.briefs-body p{margin:0 0 .7em}
.news-brief{break-inside:avoid;margin:0 0 .65em}.news-brief summary{cursor:pointer;color:var(--accent);font-weight:650}
.news-brief[open]>:not(summary){margin:.4em 0 .6em}
.map.edition-contents{display:block;margin:1em 0 1.35em;padding:.8em 1.1em;border-block:1px solid var(--rule);background:var(--wash)}
.edition-contents h2{display:inline-block;font-family:inherit;font-size:1.1em;line-height:1.4;font-weight:700;color:var(--ink);background:none;margin:0 0 .55em;padding:0}
.edition-contents summary{cursor:pointer;color:var(--accent)}
.edition-contents summary small{margin-inline-start:.75em;color:var(--muted);font-size:.76em;font-weight:500}
.edition-contents details:not([open]) h2{margin:0}
.edition-contents ol{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:.65em 1.7em}
.edition-contents li{flex:1 1 min(100%,24rem);min-width:0;border-top:1px solid var(--rule);padding-top:.4em}
@media(min-width:75rem){.edition-contents ol:has(>li:nth-child(4):last-child)>li{flex-basis:calc(50% - 1.7em)}}
.edition-contents li:before{content:none}
.edition-contents .contents-story{display:flex;align-items:baseline;gap:.65em;line-height:1.42}
.section-no{display:inline-block;white-space:nowrap;color:var(--accent);font:650 .82em/1.2 "Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
.contents-story>.section-no{flex:none;min-width:1.45em}.contents-story>span:last-child{min-width:0;flex:1}
.story>h2 .section-no{margin-inline-end:.65em;vertical-align:.12em;font-size:.63em}
.contents-story .topic{margin:0 0 .1em;font-size:.8em;font-weight:500}
.edition-contents .evidence-links{margin:.25em 0 0 1.85em;padding-inline-start:.55em;border-inline-start:2px solid var(--rule);gap:.1em .8em}
.edition-contents .evidence-links a{max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--muted);font-size:.82em}
.edition-contents .briefs-jump{display:inline-block;margin-top:.55em;font-size:.88em}
.story .story-lead{border-inline-start:3px solid var(--accent);padding-inline-start:.7em}
.story-lead:not(:has(strong))::first-line{font-weight:650}.story-lead strong{color:var(--accent)}
.topic-edition .story-lead{border-color:var(--rule)}.topic-edition .story-lead strong{color:var(--ink)}
@media(prefers-color-scheme:dark){:root{--paper:#19201d;--ink:#e5ebe4;--muted:#bac7bc;--rule:#485a4d;--accent:#98dab9;--wash:#25352d}}
@media(max-width:720px){main{padding:18px}body{font-size:16px}.mast{font-size:.9em}
 .diagram :is(ol,ul){display:grid;grid-template-columns:minmax(0,1fr)}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@media print{:root{color-scheme:light;--paper:white;--ink:black;--muted:#444;--rule:#aaa;--wash:#eee;--accent:#154b38}
body{font-size:11pt}main{padding:0;max-width:none}.map{padding:8pt}.story{margin-top:14pt}
figure,tr,h1,h2,h3{break-inside:avoid}h2,h3{break-after:avoid}.comparison{overflow:visible}}
"""


def reading_layout(document):
    """阅读已有技术报时更新排版样式，完整保留原文、图像、锚点及表格。"""
    head, boundary, body = document.partition("</head>")
    if (not boundary or '<div class="mast"><span>技术观察 · ' not in body
            or '<div class="stories">' not in body or "<style>" not in head):
        return document
    begin, _, tail = head.partition("<style>")
    previous, closed, end = tail.partition("</style>")
    if not closed or not previous.lstrip().startswith("*{box-sizing:border-box}html{scroll-behavior:smooth;"):
        return document
    if previous.replace("\r\n", "\n") == STYLE:
        return document
    style = STYLE.replace("\n", "\r\n") if "\r\n" in previous else STYLE
    return begin + "<style>" + style + closed + end + boundary + body


def write_page(path, document):
    """完整写好后再替换，浏览器与并发导出只会读到完整页面。"""
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            staging = Path(tmp.name)
            tmp.write(document.encode("utf-8"))
        staging.replace(path)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def browser_reading_path(archive, preview_dir):
    """当前版式直接打开原件；旧技术报用本机阅读副本，保留原归档与正文。"""
    try:
        original = archive.read_bytes().decode("utf-8")
        current = reading_layout(original)
        if current != original:
            preview_dir.mkdir(parents=True, exist_ok=True)
            target = preview_dir / archive.name
            write_page(target, current)
            return target
    except UnicodeDecodeError:
        pass  # 其他编码的历史 HTML 仍交给默认浏览器识别。
    except OSError as exc:
        logging.getLogger(__name__).warning("无法准备报告阅读副本，将打开原文件：%s", exc)
    return archive


def _lead_fact(text):
    """只取一个能完整读出的事实句或分句，数字、小数和型号不在中间截断。"""
    text = text.strip()
    sentence = re.match(r"[^。！？\n]+(?:[。！？]|$)", text)
    if sentence and 10 <= len(sentence[0]) <= 80:
        return sentence[0]
    clause = re.match(r"[^，；。！？\n]{12,64}[，；]", text)
    return clause[0][:-1] if clause else ""


def page(issue, label, date_label, meta):
    period = next((kind for kind, rule in PERIOD_LAYOUTS.items() if rule.label == label), None)
    rule = PERIOD_LAYOUTS.get(period)
    daily = period == "daily"
    links, stories = [], []
    briefs = ""
    for index, story in enumerate(issue.stories, 1):
        title = html.escape(story.title)
        topic = f'<span class="topic">{html.escape(story.topic)}</span>' if story.topic and story.topic != story.title else ""
        fragments, jumps = [], []
        lead_index = next((i for i, b in enumerate(story.blocks, 1) if b.html.startswith("<p>") and b.text), None)
        fact = _lead_fact(story.blocks[lead_index-1].text) if lead_index else ""
        for number, block in enumerate(story.blocks, 1):
            if not block.visual:
                markup = block.html
                if number == lead_index and not (rule and story.title == rule.briefs):
                    # 旧纯文字稿也能突出完整首句。已有链接、强调和增量标记保持原来的嵌套。
                    key = html.escape(fact)
                    if key and markup.startswith("<p>" + key):
                        markup = "<p><strong>" + key + "</strong>" + markup[3+len(key):]
                    markup = markup.replace("<p>", '<p class="story-lead">', 1)
                fragments.append(markup)
                continue
            target = f"evidence-{index}-{number}"
            hint = html.escape(block.caption or block.visual, quote=True)
            jump_label = html.escape(block.visual) + (" · " + html.escape(block.caption) if block.caption else "")
            jumps.append(f'<a href="#{target}" title="{hint}">{jump_label}</a>')
            fragments.append(f'<div id="{target}" class="visual-block">{block.html}</div>')
        shortcuts = '<span class="evidence-links">' + "".join(jumps) + '</span>' if jumps else ""
        # 相邻的说明与图表保留文档顺序，同一 HTML 可供双栏、窄屏与朗读使用。
        body = []
        i = 0
        while i < len(story.blocks):
            fragment = fragments[i]
            if story.blocks[i].html.startswith("<p>") and i + 1 < len(story.blocks) and story.blocks[i+1].visual:
                body.append('<div class="evidence-pair">' + fragment + fragments[i+1] + '</div>')
                i += 2
            else:
                body.append(fragment)
                i += 1
        if rule and story.title == rule.briefs:
            briefs = (f'<section class="daily-briefs" id="{period}-briefs"><h2>{title}</h2>'
                      f'<div class="briefs-body">{"".join(body)}</div></section>')
        else:
            number_tag = f'<span class="section-no" aria-hidden="true">{index:02}</span>'
            nav_label = topic + title
            if fact and len(story.title) <= 9 and not topic and fact.rstrip("。！？") != story.title:
                nav_label = f'<span class="topic">{title}</span>{html.escape(fact)}'
            links.append(f'<li><a class="contents-story" href="#story-{index}">{number_tag}<span>{nav_label}</span></a>{shortcuts}</li>')
            heading = f'<strong class="revision-new">{title}</strong>' if story.title_new else f"<strong>{title}</strong>"
            stories.append(f'<section class="story" id="story-{index}"><h2>{number_tag}{heading}</h2>{"".join(body)}</section>')
    briefs_link = f'<a class="briefs-jump" href="#{period}-briefs">{rule.briefs}</a>' if briefs else ""
    guide = (f'<nav class="map edition-contents" aria-label="主线导图"><details open><summary>'
             f'<h2>本期目录<small>{len(links)} 条主线</small></h2></summary><ol>'
             + "".join(links) + "</ol>" + briefs_link + "</details></nav>" if links else "")
    metadata = "" if daily else f'<div class="meta">{html.escape(meta)}</div>'
    title = html.escape(issue.title)
    edition_class = ' class="daily-edition"' if daily else ' class="topic-edition"' if label == "主题报" else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>{STYLE}</style></head><body><main{edition_class}>
<header><div class="mast"><span>技术观察 · {html.escape(label)}</span><time>{html.escape(date_label)}</time></div>
<h1>{title}</h1>{metadata}</header>
<div class="lead">{''.join(b.html for b in issue.intro)}</div>{guide}
<div class="stories">{''.join(stories)}</div>{briefs}</main></body></html>"""
