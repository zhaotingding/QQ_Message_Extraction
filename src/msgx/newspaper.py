"""将模型编排的文章转换为离线技术报和供阅读、批注及上层摘要使用的正文。"""
from __future__ import annotations

import base64
import html
import math
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps


LAYOUT_RULE = """
交付一篇离线技术报的语义 HTML，只输出 <article> 内容。先按共同的技术问题归并材料，再决定版面。
用 <h1> 写能概括本期变化的总标题，用紧接的一段 <p> 写头条导语。通常保留 2–4 条主线，材料少时一条即可。
每条主线用 <section data-topic="简短的共同主题"><h2>具体进展</h2><p>…</p></section>。
涉及同一能力、工作流或约束的不同产品、版本和群反馈放进同一节。在节内用对照或小段写清差异。同一主题沿用同一个 data-topic。
先交代最有用的变化，再写它解决什么、怎么用或有哪些实测结果。周报和月报写变化过程，合并下层报告里重复出现的事件。
从材料选择能帮助理解的图表：有可比对象时用带 caption、th、td 的 table；有步骤或分支时用 figure、figcaption 和 ol 或 ul 的 li。
有直接相关且适合公开阅读的配图时，原样引用材料里的【配图 #编号】，写成 <figure><img data-image="编号"><figcaption>这张图说明什么</figcaption></figure>。
图片编号、数值、单位和引用地址都取自材料。不用网络图片、脚本或样式。材料里的原始出处可用超链接。导图由各主线自动生成。
正文、导语、图注和单元格都计入篇幅；优先保留有价值的细节，同一事实写一次。"""

IMAGE_REF = re.compile(r"^【配图 #([1-9][0-9]{0,17})】", re.M)

DENSITY_RULE = """
导语用一两句指出本期最大的变化。每节第一段直接交代结果。解释条件或争议的文字贴着对应的图表。
同口径的多个对象用表对读，表承担具体值和单位，正文解释差异；有先后依赖用步骤图，同时存在的选择用分支图。
若表的一列有至少两个来自材料、同指标同单位的非负实测值，可在 table 上用 data-bars="2" 指定列号（从 1 开始）。
保留输入条件和单位，版本号、日期、不同任务或量纲的数字只作文字。专题标签用简短名词，标题写结论，避免目录与正文反复说同一句。"""

DAILY_NEWS_RULE = """
日报把 2–4 条主线用作栏目，每个栏目可收录多项独立进展。按当天发生的新发布、新功能、实测结果和故障新进展排序，旧事件只补充今天出现的变化。
一项进展用一个自足的 <p> 写明对象、变化和关键细节，可用 <strong> 标出短题。把同一件事的重复转述合并，同栏内不同工具、方法、结果各自保留，篇幅按新闻价值分配。
从栏目之外选取仍值得知道的当日动态，放在末尾 <section data-topic="今日简讯"><h2>今日简讯</h2>，每条用一个独立的短段写清新意。有合适的简讯才设此栏。
材料丰富时，以本次全文篇幅上限的八成至全幅为参考，优先将篇幅用于更多有实质变化的报道和细节。材料少时按实际进展收笔。
头版先给读者当天的重要变化。图解说明工作流或关系，表格呈现有意义的对照，相关原图可以紧贴对应报道。省略素材数量分布、内部编号、原话索引、调用账单和重复的核验说明。"""

BRIEFS_TITLE = "今日简讯"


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
    return Block("\n".join(filter(None, [caption, *lines])),
                 f'<div class="comparison"><table>{head}{"".join(markup)}</table></div>', "对照表", caption)


def _body_block(elem, sources, load_image):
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
        if pic and re.fullmatch(r"[1-9][0-9]{0,17}", pic.value):
            data = load_image(int(pic.value))
            if data:
                label = caption or "材料配图"
                return Block(f"【配图 #{pic.value}】{label}", f'<figure><img src="{data}" alt="{html.escape(label)}">'
                             f'<figcaption>{html.escape(label)}</figcaption></figure>', "配图", label)
        listing = elem if elem.tag in ("ul", "ol") else next(elem.descendants("ul", "ol"), None)
        if listing:
            items = [_inline(li, sources) for li in listing.descendants("li")]
            if items:
                steps = [f"{i}. {p.text.strip()}" if listing.tag == "ol" else f"• {p.text.strip()}" for i, p in enumerate(items, 1)]
                group = "".join(f"<li>{p.html}</li>" for p in items)
                head = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
                css = ' class="diagram"' if elem.tag == "figure" else ""
                return Block("\n".join(filter(None, [caption, *steps])),
                             f"<figure{css}>{head}<{listing.tag}>{group}</{listing.tag}></figure>",
                             ("步骤图" if listing.tag == "ol" else "分支图") if css else "", caption)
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


def _daily_stories(stories):
    """单独收拢简讯，多出的栏目保留标题与全部内容。"""
    main, briefs = [], Story(BRIEFS_TITLE)
    brief_names = {BRIEFS_TITLE, "技术简讯"}
    for story in stories:
        if story.title not in brief_names and story.topic not in brief_names and len(main) < 4:
            main.append(story)
            continue
        if story.title not in brief_names:
            briefs.blocks.append(_subhead(story.title))
        briefs.blocks.extend(story.blocks)
    if briefs.blocks:
        main.append(briefs)
    return main


def prepare(source, fallback_title, render_markdown, sources, load_image, *, daily=False):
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
                block = _body_block(elem, sources, load_image)
                if block.text:
                    blocks.append(block)
        if not (issue.intro or any(s.blocks for s in issue.stories)):
            raise ValueError("模型返回的 HTML 缺少可读正文")
    else:
        # 旧快照、自定义 Markdown 和普通文本继续原样入库，出版时同样提供主线导航。
        pending = []
        for line in [*source.splitlines(), ""]:
            if daily:
                line = IMAGE_REF.sub("", line, count=1)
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

    if daily:
        issue.stories = _daily_stories(issue.stories)
    elif len(issue.stories) > 4:
        briefs = Story("技术简讯")
        for extra in issue.stories[3:]:
            briefs.blocks.extend([_subhead(extra.title), *extra.blocks])
        issue.stories[3:] = [briefs]
    if semantic:
        parts = ["# " + issue.title, *(b.text for b in issue.intro)]
        for story in issue.stories:
            parts.extend(["## " + story.title, *(b.text for b in story.blocks)])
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
.stories{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px 36px;align-items:start}
.story{min-width:0;scroll-margin-top:1em;border-top:2px solid var(--ink);overflow-wrap:anywhere}
.story:only-child,.story:has(.comparison),.story:has(.diagram){grid-column:1/-1}
.story{container-type:inline-size}.story>p{max-width:60em}
.evidence-pair{display:grid;gap:0}.evidence-pair>*{min-width:0}
@container(min-width:54rem){.evidence-pair{grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:1.5em;align-items:start}.evidence-pair :is(figure,.comparison){margin-top:.5em}}
.bar-track{display:block;width:100%;min-width:3em;height:4px;background:var(--rule);margin:.25em 0}.bar-track i{display:block;height:100%;background:var(--accent)}
.revision-new{color:var(--accent);font-weight:650;text-decoration:underline;text-decoration-style:dotted;text-underline-offset:.22em}
.updated-visual{border-inline-start:3px solid var(--accent);padding-inline-start:.7em}
figure,.comparison{margin:1.1em 0 1.4em}figure img{display:block;width:auto;max-width:100%;max-height:540px;object-fit:contain;border:1px solid var(--rule)}
figcaption{margin:.35em 0}.diagram{border-block:1px solid var(--rule);padding:.5em 0}
.diagram figcaption,caption{font-weight:700;color:var(--accent);text-align:left}
.diagram :is(ol,ul){display:flex;flex-wrap:wrap;gap:.65em;list-style:none;padding:0;margin:.55em 0}
.diagram li{flex:1 1 8em;padding:.5em .7em;background:var(--wash);border-left:3px solid var(--accent)}
.diagram ol{counter-reset:step}.diagram ol li{counter-increment:step}.diagram ol li:before{content:counter(step) ". ";color:var(--accent);font-weight:bold}
.comparison{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:.95em}caption{padding:0 0 .4em}
td,th{text-align:left;vertical-align:top;padding:.48em .65em;border-bottom:1px solid var(--rule)}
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
@media screen and (min-width:1000px){
 .daily-front:has(>.map):not(:has(.visual-block)){display:grid;grid-template-columns:minmax(0,2.8fr) minmax(14em,1fr);gap:1.5em;align-items:start}
 .daily-front:not(:has(.visual-block))>.map{display:block;margin:0}
 .daily-front:not(:has(.visual-block))>.map h2{display:inline-block}
 .daily-front:not(:has(.visual-block))>.map ul{grid-template-columns:minmax(0,1fr);gap:.65em;margin:.6em 0 .25em .45em}
 .daily-front:not(:has(.visual-block))>.map ul:before{content:none}
}
.briefs-body p{margin:0 0 .7em}
@media(prefers-color-scheme:dark){:root{--paper:#19201d;--ink:#e5ebe4;--muted:#bac7bc;--rule:#485a4d;--accent:#98dab9;--wash:#25352d}}
@media(max-width:720px){.stories{display:block}.story{margin-top:1.5em}main{padding:18px}body{font-size:16px}.mast{font-size:.9em}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@media print{:root{color-scheme:light;--paper:white;--ink:black;--muted:#444;--rule:#aaa;--wash:#eee;--accent:#154b38}
body{font-size:11pt}main{padding:0;max-width:none}.stories,.evidence-pair{display:block}.map{padding:8pt}.story{margin-top:14pt;container-type:normal}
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
    return begin + "<style>" + STYLE + closed + end + boundary + body


def page(issue, label, date_label, meta):
    daily = label == "日报"
    links, stories = [], []
    briefs = ""
    for index, story in enumerate(issue.stories, 1):
        title = html.escape(story.title)
        topic = f'<span class="topic">{html.escape(story.topic)}</span>' if story.topic and story.topic != story.title else ""
        fragments, jumps = [], []
        for number, block in enumerate(story.blocks, 1):
            if not block.visual:
                fragments.append(block.html)
                continue
            target = f"evidence-{index}-{number}"
            hint = html.escape(block.caption or block.visual, quote=True)
            jumps.append(f'<a href="#{target}" title="{hint}" aria-label="{html.escape(block.visual)}：{hint}">{html.escape(block.visual)}</a>')
            fragments.append(f'<div id="{target}" class="visual-block">{block.html}</div>')
        shortcuts = '<span class="evidence-links">' + "".join(jumps) + '</span>' if jumps else ""
        # 只配对相邻的解释和证据，保持手机单栏及朗读时的原始顺序。
        body = []
        i = 0
        while i < len(story.blocks):
            fragment = fragments[i]
            if fragment.startswith("<p>") and i + 1 < len(story.blocks) and story.blocks[i+1].visual:
                body.append('<div class="evidence-pair">' + fragment + fragments[i+1] + '</div>')
                i += 2
            else:
                body.append(fragment)
                i += 1
        if daily and story.title == BRIEFS_TITLE:
            briefs = (f'<section class="daily-briefs" id="daily-briefs"><h2>{title}</h2>'
                      f'<div class="briefs-body">{"".join(body)}</div></section>')
        else:
            nav_title = html.escape(story.topic or story.title) if daily else topic + title
            links.append(f'<li><a href="#story-{index}">{nav_title}</a>{shortcuts}</li>')
            heading = f'<strong class="revision-new">{title}</strong>' if story.title_new else f"<strong>{title}</strong>"
            stories.append(f'<section class="story" id="story-{index}"><h2>{heading}</h2>{"".join(body)}</section>')
    if briefs and links:
        links.append(f'<li><a class="briefs-jump" href="#daily-briefs">{BRIEFS_TITLE}</a></li>')
    guide = (f'<nav class="map" aria-label="主线导图"><h2>{"今日主线" if daily else "本期主线"}</h2><ul>'
             + "".join(links) + "</ul></nav>" if len(links) > 1 else "")
    # 日报先展示头条，再用短导航进入其它报道。周月和主题报沿用总览在前的顺序。
    front = f'<div class="daily-front">{stories.pop(0)}{guide}</div>' if daily and stories else guide
    metadata = "" if daily else f'<div class="meta">{html.escape(meta)}</div>'
    title = html.escape(issue.title)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>{STYLE}</style></head><body><main{' class="daily-edition"' if daily else ''}>
<header><div class="mast"><span>技术观察 · {html.escape(label)}</span><time>{html.escape(date_label)}</time></div>
<h1>{title}</h1>{metadata}</header>
<div class="lead">{''.join(b.html for b in issue.intro)}</div>{front}
<div class="stories">{''.join(stories)}</div>{briefs}</main></body></html>"""
