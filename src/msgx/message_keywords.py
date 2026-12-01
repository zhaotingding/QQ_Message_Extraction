"""本地关键词规则；只匹配已有文字，不触发 OCR 或模型调用。"""
from __future__ import annotations

import re
from functools import lru_cache


# 只提取明确的字面词与备选词。其余正则由 re 自身执行，保留前瞻和捕获组语义。
_WILDCARD = r"(?:\.|\[\\s\\S\])(?:[+*]|\{\d*,\d*\})\??"
_LITERAL = r"(?:\\[^\w\s]|[^\\.^$*+?{}()\[\]|])"
_OPTIONS = rf"{_LITERAL}*(?:\|{_LITERAL}*)*"
_WRAPPED = re.compile(rf"(?:{_WILDCARD}|\A\^?)(?:\(\?:(?P<choices>{_OPTIONS})\)|(?P<word>{_LITERAL}+))"
                      rf"(?:{_WILDCARD})?(?:\$|\\Z)?\Z")


@lru_cache(maxsize=256)
def _word_selector(expression):
    if re.fullmatch(_OPTIONS, expression):
        start, end = 0, len(expression)
    else:
        tail = _WRAPPED.search(expression)
        if tail is None:
            return expression, None
        start, end = tail.span(tail.lastgroup)
    # 旧规则中「重置|灰度|」的最后一项会让任何消息入选。保留原规则供编辑，
    # 查询与呈现共用去掉空项的表达式，转义的竖线仍然属于词本身。
    words = re.findall(rf"{_LITERAL}+", expression[start:end])
    if not words:
        raise ValueError("关键词备选项中至少需要一个非空词")
    alternatives = "|".join(words)
    return expression[:start] + alternatives + expression[end:], re.compile(alternatives, re.IGNORECASE)


def compile_rules(lines: list[str]) -> tuple:
    rules = []
    seen = set()
    for number, line in enumerate(lines, 1):
        label = line.strip()
        if not label or label in seen:
            continue
        expression = label[3:] if label.startswith("re:") else re.escape(label)
        if not expression:
            raise ValueError(f"第 {number} 行正则表达式不能为空")
        try:
            effective, _ = _word_selector(expression)
            pattern = re.compile(effective, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"第 {number} 行正则表达式无效：{exc}") from exc
        rules.append((label, pattern))
        seen.add(label)
    return tuple(rules)


def matching_fields(rules: tuple, *fields: str) -> list[str]:
    return [label for label, pattern in rules
            if any(field and pattern.search(field) for field in fields)]


def matching_message(rules: tuple, row: dict) -> list[str]:
    fields = [row.get(key) or "" for key in ("text", "ocr_text", "vision_text")]
    for image in row.get("images") or []:
        fields.extend((image.get("ocr_text") or "", image.get("vision_text") or ""))
    return matching_fields(rules, *fields)


def _hit_spans(pattern, text):
    _, words = _word_selector(pattern.pattern)
    for match in pattern.finditer(text):
        if words is not None:
            yield from (word.span() for word in words.finditer(text, match.start(), match.end()))
        elif "keyword" in pattern.groupindex:
            if match.end("keyword") > match.start("keyword"):
                yield match.span("keyword")
        elif pattern.groups:
            context = re.search(_WILDCARD, pattern.pattern)
            yield from (span for span in match.regs[1:] if span[1] > span[0]
                        and not (context and span == match.span() == (0, len(text))))
        elif match.end() > match.start():
            if not re.search(_WILDCARD, pattern.pattern):
                yield match.span()
        else:
            break  # 只断言位置的规则没有可标绿的正文。


def _marked_parts(text, spans, start, end):
    parts = []
    pos = start
    for a, b in spans:
        if a >= end:
            break
        if b <= pos:
            continue
        if pos < a:
            parts.append((text[pos:a], False))
        parts.append((text[max(a, pos):min(b, end)], True))
        pos = min(b, end)
    parts.append((text[pos:end] + ("…" if end < len(text) else ""), False))
    return parts


def detail_marks(rules, text):
    """只在打开详情时分段完整原文。未命中的字段沿用界面上已有的纯文本。"""
    spans = sorted(span for _, pattern in rules for span in _hit_spans(pattern, text))
    return _marked_parts(text, spans, 0, len(text)) if spans else []


def keyword_preview(rules, row):
    fields = [("", row.get("plain_text") or row.get("text") or "")]
    images = row.get("images") or []
    for item in [*images, row]:
        fields.extend((label, item.get(key) or "") for label, key in (("OCR · ", "ocr_text"), ("图片识别 · ", "vision_text")))
    fields = list(dict.fromkeys((label, value) for label, value in fields if value))
    hits = [[] for _ in fields]
    labels = []
    matched = row["keyword_matches"] if "keyword_matches" in row else matching_message(rules, row)
    for rule, pattern in rules:
        if rule not in matched:
            continue
        examples = {}
        for index, (_, text) in enumerate(fields):
            for start, end in _hit_spans(pattern, text):
                example = text[start:end]
                examples.setdefault(example.casefold(), example)
                hits[index].append((start, end))
                if len(hits[index]) >= 100:
                    break
        labels.append({"rule": rule, "examples": list(examples.values())})

    # 取实际命中所在字段，留出前后文，逐图 OCR 也能直接看到。
    index = next((i for i, spans in enumerate(hits) if spans), 0)
    prefix, text = fields[index] if fields else ("", "（无文本）")
    spans = sorted(hits[index]) if hits else []
    # 单行预览只在首个命中前留少量文字，窄列中也能看到 OCR 的命中位置。
    start = spans[0][0] - 8 if spans and spans[0][0] > 12 else 0
    end = min(len(text), start + 280)
    parts = [(prefix + ("…" if start else ""), False), *_marked_parts(text, spans, start, end)]
    source_field = {"OCR · ": "ocr_text", "图片识别 · ": "vision_text"}.get(prefix)
    image_id = next((im.get("id") for im in images if im.get(source_field) == text), None) if source_field else None
    return {"keyword_excerpt": parts, "keyword_labels": labels, "keyword_image_id": image_id}
