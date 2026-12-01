"""主题报的图表数据和单文件版面。模型只能提交数据，元素与样式由本机生成。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html import escape
from pathlib import Path
import re
import tempfile

from . import newspaper
from .time_rules import BEIJING


def visual_data(raw, images):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("主题图表需要类型和数据")
    kind = raw.get("kind")
    caption = raw.get("caption", "")
    if not isinstance(caption, str):
        raise ValueError("图表标题无效")
    visual = {"kind": kind, "caption": caption.strip()}
    if kind == "table":
        columns, rows = raw.get("headers"), raw.get("rows")
        if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c.strip() for c in columns):
            raise ValueError("对照表缺少列标题")
        if not isinstance(rows, list) or not rows:
            raise ValueError("对照表缺少数据行")
        if any(not isinstance(r, list) or len(r) != len(columns) or
               not all(type(c) in (str, int, float) for c in r) for r in rows):
            raise ValueError("对照表的数据须与列标题对应")
        visual.update(headers=columns, rows=[[str(c) for c in r] for r in rows])
        if type(raw.get("bar_column")) is int and 1 <= raw["bar_column"] <= len(columns):
            visual["bar_column"] = raw["bar_column"]
    elif kind in ("steps", "branches"):
        items = raw.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(t, str) and t.strip() for t in items):
            raise ValueError("关系图或步骤图缺少节点")
        visual["items"] = [s.strip() for s in items]
    elif kind == "image":
        ident = raw.get("image_id")
        if type(ident) is not int or ident not in images:
            raise ValueError("配图编号不在本次主题材料中")
        visual.update(image_id=ident, day=images[ident])
    else:
        raise ValueError("未知的主题图表类型")
    return visual


def _marked(text, parts, baseline):
    if baseline or not parts or "".join(s for s, _ in parts) != text:
        return escape(text)
    return "".join(f'<span class="revision-new">{escape(s)}</span>' if added else escape(s) for s, added in parts)


def visual_additions(before, visual):
    """按行名和列名对齐对照表。重排位置不把已存在的数据标成新增。"""
    if not visual or visual == before:
        return {}
    old = before if before and before["kind"] == visual["kind"] else {}
    if visual["kind"] == "table":
        known = {(row[0], col, cell) for row in old.get("rows", []) for col, cell in zip(old["headers"], row)}
        cells = []
        for i, row in enumerate(visual["rows"]):
            for j, (col, cell) in enumerate(zip(visual["headers"], row)):
                if (row[0], col, cell) not in known:
                    cells.append([i, j])
        return {"cells": cells}
    if visual["kind"] in ("steps", "branches"):
        return {"items":[i for i,v in enumerate(visual["items"]) if v not in old.get("items", [])]}
    return {}


def _visual_block(visual, marks, store, media_root):
    kind, caption = visual["kind"], visual["caption"]
    if kind == "table":
        rows = [[("th", newspaper.Block(s, escape(s))) for s in visual["headers"]]]
        cells = {tuple(pos) for pos in marks.get("cells", [])}
        for i, row in enumerate(visual["rows"]):
            rows.append([("td", newspaper.Block(s, f'<span class="revision-new">{escape(s)}</span>' if (i,j) in cells else escape(s)))
                         for j,s in enumerate(row)])
        return newspaper.comparison_block(caption, rows, visual.get("bar_column", ""))
    if kind == "image":
        day = date.fromisoformat(visual["day"])
        start, end = (int(datetime.combine(d, time.min, BEIJING).timestamp()) for d in (day, day+timedelta(days=1)))
        path = store.report_image_path(visual["image_id"], start, end)
        data = newspaper.image_data(path, media_root)
        if not data:
            return newspaper.Block(caption, f"<p>{escape(caption)}</p>")
        return newspaper.Block(caption, f'<figure><img src="{data}" alt="{escape(caption)}"><figcaption>{escape(caption)}</figcaption></figure>',
                               "配图", caption)
    tag = "ol" if kind == "steps" else "ul"
    changed = set(marks.get("items", []))
    items = "".join(f'<li class="revision-new">{escape(s)}</li>' if i in changed else f"<li>{escape(s)}</li>"
                    for i,s in enumerate(visual["items"]))
    return newspaper.Block(caption, f'<figure class="diagram"><figcaption>{escape(caption)}</figcaption><{tag}>{items}</{tag}></figure>',
                           "步骤图" if tag == "ol" else "分支图", caption)


def topic_html(store, row, media_root):
    issue = newspaper.Edition(row["name"])
    baseline = row.get("baseline", row["revision"] <= 1)
    overview = row.get("overview", "")
    if overview:
        issue.intro.append(newspaper.Block(overview, "<p>"+_marked(overview, row.get("overview_parts"), baseline)+"</p>"))
    for section in row["sections"]:
        story = newspaper.Story(section["title"], title_new=bool(section.get("title_new") and not baseline))
        body = _marked(section["body"], section.get("parts"), baseline)
        story.blocks.append(newspaper.Block(section["body"], "<p>"+body.replace("\n", "<br>")+"</p>"))
        if section.get("visual"):
            block = _visual_block(section["visual"], {} if baseline else section.get("visual_marks", {}), store, media_root)
            if section.get("visual_new") and not baseline:
                block.html = '<div class="updated-visual" aria-label="本次更新的图表">'+block.html+'</div>'
            story.blocks.append(block)
        issue.stories.append(story)
    terms = "、".join(row.get("keywords") or [row["name"]])
    empty_source = sha256(b"").hexdigest()
    days = sum(value != empty_source for value in row["sources"].values())
    meta = f"第 {row['revision']} 版 · {days} 份相关日报 · 匹配词 {terms}"
    if not baseline:
        meta += " · 绿色标注本次更新"
    stamp = datetime.fromtimestamp(row["updated_at"], BEIJING).strftime("%Y.%m.%d")
    return newspaper.page(issue, "主题报", stamp, meta)


def export_topic(store, row, report_dir, media_root):
    folder = Path(report_dir) / "主题报"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[^\w.-]', '_', row["name"])[:52]
    ident = sha256(row["topic_key"].encode()).hexdigest()[:8]
    path = folder / f"主题报_{name}_{ident}_r{int(row['revision'])}.html"
    document = topic_html(store, row, media_root)
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", mode="w", encoding="utf-8", delete=False) as tmp:
            staging = Path(tmp.name)
            tmp.write(document)
        staging.replace(path)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)
    return path
