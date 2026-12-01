"""将模型编排的文章转换为离线技术报和供阅读、批注及上层摘要使用的正文。"""
from __future__ import annotations

import base64
import html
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


@dataclass
class Story:
    title: str
    topic: str = ""
    blocks: list[Block] = field(default_factory=list)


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


def _body_block(elem, sources, load_image):
    if elem.tag == "table":
        caption = next((c.text().strip() for c in elem.descendants("caption")), "")
        rows, lines = [], []
        for tr in elem.descendants("tr"):
            cells = list(tr.descendants("th", "td"))
            if cells:
                parts = [_inline(c, sources) for c in cells]
                lines.append(" ｜ ".join(p.text.strip() for p in parts))
                rows.append("<tr>" + "".join(f"<{c.tag}>{p.html}</{c.tag}>" for c, p in zip(cells, parts)) + "</tr>")
        if rows:
            head = f"<caption>{html.escape(caption)}</caption>" if caption else ""
            return Block("\n".join(filter(None, [caption, *lines])),
                         f'<div class="comparison"><table>{head}{"".join(rows)}</table></div>')
    if elem.tag in ("figure", "ul", "ol"):
        caption = next((c.text().strip() for c in elem.descendants("figcaption")), "")
        pic = next(elem.descendants("img"), None)
        if pic and re.fullmatch(r"[1-9][0-9]{0,17}", pic.value):
            data = load_image(int(pic.value))
            if data:
                label = caption or "材料配图"
                return Block(f"【配图 #{pic.value}】{label}", f'<figure><img src="{data}" alt="{html.escape(label)}">'
                             f'<figcaption>{html.escape(label)}</figcaption></figure>')
        listing = elem if elem.tag in ("ul", "ol") else next(elem.descendants("ul", "ol"), None)
        if listing:
            items = [_inline(li, sources) for li in listing.descendants("li")]
            if items:
                steps = [f"{i}. {p.text.strip()}" if listing.tag == "ol" else f"• {p.text.strip()}" for i, p in enumerate(items, 1)]
                group = "".join(f"<li>{p.html}</li>" for p in items)
                head = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
                css = ' class="diagram"' if elem.tag == "figure" else ""
                return Block("\n".join(filter(None, [caption, *steps])),
                             f"<figure{css}>{head}<{listing.tag}>{group}</{listing.tag}></figure>")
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


def prepare(source, fallback_title, render_markdown, sources, load_image):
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
                blocks = section(topic, elem.text().strip())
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

    if len(issue.stories) > 4:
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
main{max-width:1140px;margin:0 auto;padding:clamp(18px,4vw,58px)}
.mast{display:flex;align-items:baseline;justify-content:space-between;gap:1em;border-block:4px double var(--ink);
 padding:.35em 0;font-weight:700;color:var(--accent)}.mast time{font-weight:500;font-variant-numeric:tabular-nums}
h1,h2,h3{font-family:Georgia,"Noto Serif CJK SC","Songti SC",SimSun,serif;line-height:1.3;text-wrap:balance}
h1{font-size:clamp(32px,4.2vw,50px);margin:.48em 0 .22em;letter-spacing:-.025em}
h2{font-size:clamp(23px,2.6vw,32px);margin:.45em 0}h3{font-size:1.16em}
.meta,figcaption{color:var(--muted);font-size:.88em}.meta{margin-bottom:1.4em}
.lead{font-size:clamp(18px,2.1vw,23px);max-width:48em}.lead p{margin:.55em 0}
p{margin:.6em 0 1em}a{color:var(--accent);text-underline-offset:.2em;overflow-wrap:anywhere}a:focus-visible{outline:3px solid currentColor;outline-offset:3px}
.map{display:grid;grid-template-columns:max-content minmax(0,1fr);align-items:center;
 padding:22px clamp(16px,3vw,32px);margin:1.5em 0 2em;background:var(--wash)}
.map h2{font-family:inherit;font-size:1em;margin:0;padding:.35em .7em;background:var(--accent);color:var(--paper)}
.map ul{list-style:none;margin:0 0 0 1em;padding:0 0 0 1.2em;border-left:2px solid var(--accent);display:grid;gap:.7em;position:relative}
.map ul:before{content:"";position:absolute;top:50%;left:-1.1em;width:1.1em;border-top:2px solid var(--accent)}
.map li{position:relative}.map li:before{content:"";position:absolute;left:-1.2em;top:50%;width:.9em;border-top:1px solid var(--accent)}
.map a{font-weight:650;text-decoration:none}.map a:hover{text-decoration:underline}.map .topic{color:var(--muted);font-size:.84em;margin-right:.7em}
.stories{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px 36px;align-items:start}
.story{min-width:0;scroll-margin-top:1em;border-top:2px solid var(--ink);overflow-wrap:anywhere}
.story:first-child,.story:only-child{grid-column:1/-1}.story:first-child>p{max-width:52em}
figure,.comparison{margin:1.1em 0 1.4em}figure img{display:block;width:auto;max-width:100%;max-height:540px;object-fit:contain;border:1px solid var(--rule)}
figcaption{margin:.35em 0}.diagram{border-block:1px solid var(--rule);padding:.5em 0}
.diagram figcaption,caption{font-weight:700;color:var(--accent);text-align:left}
.diagram :is(ol,ul){display:flex;flex-wrap:wrap;gap:.65em;list-style:none;padding:0;margin:.55em 0}
.diagram li{flex:1 1 8em;padding:.5em .7em;background:var(--wash);border-left:3px solid var(--accent)}
.diagram ol{counter-reset:step}.diagram ol li{counter-increment:step}.diagram ol li:before{content:counter(step) ". ";color:var(--accent);font-weight:bold}
.comparison{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:.95em}caption{padding:0 0 .4em}
td,th{text-align:left;vertical-align:top;padding:.48em .65em;border-bottom:1px solid var(--rule)}
th{background:var(--wash);color:var(--accent)}blockquote,.ref{border-left:3px solid var(--rule);padding-left:1em;color:var(--muted)}
@media(prefers-color-scheme:dark){:root{--paper:#19201d;--ink:#e5ebe4;--muted:#bac7bc;--rule:#485a4d;--accent:#98dab9;--wash:#25352d}}
@media(max-width:720px){.stories{display:block}.story{margin-top:1.5em}main{padding:18px}body{font-size:16px}.mast{font-size:.9em}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@media print{:root{color-scheme:light;--paper:white;--ink:black;--muted:#444;--rule:#aaa;--wash:#eee;--accent:#154b38}
body{font-size:11pt}main{padding:0;max-width:none}.stories{display:block}.map{padding:8pt}.story{margin-top:14pt}
figure,tr,h1,h2,h3{break-inside:avoid}h2,h3{break-after:avoid}.comparison{overflow:visible}}
"""


def page(issue, label, date_label, meta):
    links, stories = [], []
    for index, story in enumerate(issue.stories, 1):
        title = html.escape(story.title)
        topic = f'<span class="topic">{html.escape(story.topic)}</span>' if story.topic and story.topic != story.title else ""
        links.append(f'<li><a href="#story-{index}">{topic}{title}</a></li>')
        body = "".join(b.html for b in story.blocks)
        stories.append(f'<section class="story" id="story-{index}"><h2><strong>{title}</strong></h2>{body}</section>')
    guide = ('<nav class="map" aria-label="主线导图"><h2>本期主线</h2><ul>' + "".join(links) + "</ul></nav>"
             if len(links) > 1 else "")
    title = html.escape(issue.title)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>{STYLE}</style></head><body><main>
<header><div class="mast"><span>技术观察 · {html.escape(label)}</span><time>{html.escape(date_label)}</time></div>
<h1>{title}</h1><div class="meta">{html.escape(meta)}</div></header>
<div class="lead">{''.join(b.html for b in issue.intro)}</div>{guide}
<div class="stories">{''.join(stories)}</div></main></body></html>"""
