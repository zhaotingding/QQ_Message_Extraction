"""界面偏好的读写与叠加。

设计原则（与 config.yaml 的分工）：
  * `config.yaml` 受 Git 管理，是**团队共享**的默认配置，界面永不改写它。
  * `.ui/preferences.yaml` 是**每个人本地**的偏好，不入库，由界面自由读写。

服务进程通过环境变量 `MSGX_PREFS` 获得偏好文件路径，在 `config.load()` 里叠加。
摘要提示词和目标字数随每次手动请求传入；其他服务设置在重启后生效。
"""
from __future__ import annotations

from copy import deepcopy
import os
import re
from pathlib import Path

from . import yaml_config

# 偏好文件的默认位置（相对项目根）
PREFS_REL = Path(".ui") / "preferences.yaml"
ENV_PREFS = "MSGX_PREFS"

# 本地 OneBot 事件已核对的 Q群管家账号；精确名称用于兼容缺少账号的旧记录。
QGROUP_MANAGER_ID = "2854196310"
QGROUP_MANAGER_NAME = "Q群管家"
DEFAULT_BLOCKED_SENDERS = (QGROUP_MANAGER_NAME, "智能客服")

# 消息类型过滤默认关闭；发言人名单可在界面增删，空列表表示不过滤发言人。
DEFAULTS: dict = {
    "summary_prompt": "",    # 空 = 沿用 config.yaml 或内置提示词
    "summary_target_chars": 3000,
    "groups": [],             # 空 = 关注全部群（群列表是「全选/多选」语义，空即全部）
    "message_keywords": [],  # 普通关键词；re: 前缀表示正则表达式
    "filters": {
        "blocked_senders": list(DEFAULT_BLOCKED_SENDERS),
        "skip_face_only": False,    # 纯表情 / 表情包
        "skip_image_only": False,   # 纯图片（无任何文字）
        "skip_forward": False,      # 合并转发
        "skip_record": False,       # 语音
        "min_text_length": 0,       # 普通短消息不接收，本人关联短消息仅本地保留（0 = 不过滤）
    },
    # 仅供参考展示，不入库
    "ui": {"last_tab": 0},
    # 上次群发时勾选的接收群。空列表 = 一个都不预选（默认不选任何群，
    # 必须自己勾；勾过的下次预览自动恢复）。只是界面记忆，不参与服务配置。
    "broadcast_groups": [],
    "qq_account": "",
    "napcat_dir": "",        # 每台电脑的安装目录，不写入团队默认配置。
    "qq_path": "",           # 可选 QQ.exe 路径；空值沿用 NapCat 自动查找。
    # DeepSeek 平台登录态 token（查真实消费用）。**留空 = 沿用 config.yaml**。
    # 说明：它是短期凭证，存在本地偏好文件里（.ui/ 不入版本库），不会进 Git。
    "platform_token": "",
}

# 已知的消息占位符（models.py 生成的）。过滤判定要基于「去掉占位符后的实际文本」，
# 否则 "[图片]" 这 4 个字符会被误判成一条有内容的短消息。
_PLACEHOLDER_RE = re.compile(
    r"\[(?:图片|表情|表情包|合并转发|语音|视频|record|video|forward|文件:[^\]]*)\]|@全体成员"
)


def prefs_path(root: Path | str) -> Path:
    return Path(root) / PREFS_REL


def load(path: Path | str | None = None) -> dict:
    """读取偏好。文件不存在或损坏时返回默认值（并保留原始文件不动）。"""
    p = Path(path) if path else None
    if p is None or not p.exists():
        return deepcopy(DEFAULTS)
    try:
        data = yaml_config.read(p)
    except (OSError, ValueError):
        return deepcopy(DEFAULTS)
    return _merge(deepcopy(DEFAULTS), data if isinstance(data, dict) else {})


def save(prefs: dict, path: Path | str) -> None:
    """原子写入：先写临时文件再替换，避免中途中断留下半份 YAML。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    if "api" in prefs:
        from .api_settings import validate
        prefs = {**prefs, "api": validate(prefs["api"], stored=True)}  # 保存主题等无关偏好时允许保留旧档案。
    if "api_profiles" in prefs:
        from .api_settings import catalog
        profiles, active = catalog({}, prefs)
        prefs = {**prefs, "api_profiles": profiles, "active_api_profile": active, "api": profiles[active]}
    payload = yaml_config.dumps(prefs)
    tmp.write_text(payload, encoding="utf-8", newline="\n")
    tmp.replace(p)


def update(values: dict, path: Path | str) -> dict:
    """局部更新最新本地文件；独立模块保存不能覆盖其他模块刚落盘的值。"""
    p = Path(path)
    current = yaml_config.read(p) if p.exists() else {}  # 损坏文件必须报错，不用默认值覆盖原件。
    if not isinstance(current, dict):
        raise ValueError("本地偏好必须是 YAML 对象，原文件未修改")
    result = {**current, **values}  # 调用方明确提供整个模块，false、0与空列表均原样保留。
    save(result, p)
    return result


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_raw(path: Path | str | None = None) -> dict:
    """只读文件里**真实写了**的内容，不做默认值填充。

    用途：区分「用户从没设置过」和「用户就是选了默认值」。界面靠它决定某个
    开关要不要回退到 config.yaml 里的团队默认值 —— 填了默认值的 `load()`
    会把两种情形抹平成一样的，那样 config.yaml 里的默认值就永远不生效。
    """
    p = Path(path) if path else None
    if p is None or not p.exists():
        return {}
    try:
        data = yaml_config.read(p)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_from_env(*, strict: bool = True) -> dict | None:
    """服务进程侧：若设置了 MSGX_PREFS 且文件存在，返回偏好；否则 None。"""
    raw = os.environ.get(ENV_PREFS)
    if not raw:
        return None
    p = Path(raw)
    try:
        raw = yaml_config.read(p)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(f"本机偏好读取失败，请修复 {p} 后再启动服务：{exc}") from exc
        return None
    prefs = _merge(deepcopy(DEFAULTS), raw)
    # 界面可以填充空白控件，运行配置只叠加用户写过的项。保存主题不得清空账号或群范围。
    return {key: (raw[key] if key == "filters" else prefs[key]) for key in raw}


def apply_to_config(cfg: dict, prefs: dict) -> dict:
    """把偏好叠加到配置字典上（返回新字典，不修改入参）。

    只覆盖界面明确管理的字段。未设置或为空的项保持 config.yaml 的值不变 ——
    这样「界面留空」等于「沿用配置文件」，而不是「清空」。
    """
    out = deepcopy(cfg)
    if "image_analysis" in prefs:
        from .image_policy import validate_analysis
        media = out.setdefault("media", {})
        media["analysis"] = validate_analysis({**media.get("analysis", {}), **prefs["image_analysis"]})
    if "image_api_profile" in prefs:
        out.setdefault("media", {})["image_api_profile"] = str(prefs["image_api_profile"] or "")
    if "topic_prompt" in prefs:
        out.setdefault("summary", {})["topic_prompt"] = prefs["topic_prompt"]
    if "prompt_evolution" in prefs:
        out.setdefault("summary", {})["prompt_evolution"] = dict(prefs["prompt_evolution"])

    prompt = str(prefs.get("summary_prompt") or "").strip()
    if prompt:
        # 保留主 YAML 的原值，供下次任务在用户清空个人覆盖时读回。
        out.setdefault("_base_summary_prompt", out.get("summary", {}).get("prompt", ""))
        out.setdefault("summary", {})["prompt"] = prompt
    try:
        target_chars = int(prefs.get("summary_target_chars") or 0)
        if target_chars > 0:
            out.setdefault("summary", {})["target_chars"] = target_chars
    except (TypeError, ValueError):
        pass

    if "groups" in prefs:
        out["watch"]["groups"] = [str(g).strip() for g in prefs["groups"] if str(g).strip()]
    if "filters" in prefs:
        filters = {**out.get("filters", {}), **prefs["filters"]}
        filters["blocked_senders"] = blocked_senders(filters)
        for key in ("skip_face_only", "skip_image_only", "skip_forward", "skip_record"):
            filters[key] = bool(filters.get(key, False))
        try:
            filters["min_text_length"] = max(0, int(filters.get("min_text_length") or 0))
        except (TypeError, ValueError):
            filters["min_text_length"] = 0
        out["filters"] = filters

    if "qq_account" in prefs:
        out.setdefault("napcat", {})["account"] = str(prefs.get("qq_account") or "").strip()
    for local, key in (("napcat_dir", "dir"), ("qq_path", "qq_path")):
        if local in prefs:
            out.setdefault("napcat", {})[key] = str(prefs.get(local) or "").strip()

    # 平台 token：留空 = 沿用 config.yaml。
    token = str(prefs.get("platform_token") or "").strip()
    if token:
        out.setdefault("billing", {})["platform_token"] = token

    if "api_profiles" in prefs:
        from .api_settings import apply, catalog
        profiles, active = catalog(cfg, prefs)
        out = apply(out, profiles[active])
        out.update(api_profiles=profiles, active_api_profile=active)
    elif "api" in prefs:
        from .api_settings import apply
        out = apply(out, prefs["api"])
    return out


# ---------- 过滤判定 ----------

def blocked_senders(filters: dict) -> list[str]:
    """缺失名单用默认值，显式空名单保留；去空白、空项和重复名称。"""
    names = filters.get("blocked_senders", DEFAULT_BLOCKED_SENDERS)
    return list(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip()))


def plain_text(text: str) -> str:
    """去掉所有占位符与 @全体成员后的实际文本。"""
    return _PLACEHOLDER_RE.sub("", text or "").strip()


RELATED_ONLY = "仅保留本人关联消息"


def skip_reason(msg, filters: dict, *, related: bool = False) -> str:
    """返回过滤原因；空字符串表示正常接收，关联短消息只保留本地记录。

    msg 是 models.Msg 实例。判定全部基于已归一化的字段，不依赖原始事件。
    """
    names = blocked_senders(filters)
    name = (msg.sender_name or "").strip()
    if QGROUP_MANAGER_NAME in names and str(msg.sender_id) == QGROUP_MANAGER_ID:
        return f"过滤发言人: {QGROUP_MANAGER_NAME}"
    if name in names:
        return f"过滤发言人: {name}"
    if msg.link_only:
        return RELATED_ONLY if related else "空消息"
    if not filters:
        return ""

    text = msg.text or ""
    body = plain_text(text)

    if filters.get("skip_face_only") and not body:
        # 文本里只剩 [表情] / [表情包] → 纯表情消息
        stripped_all = text
        for marker in ("[表情]", "[表情包]"):
            stripped_all = stripped_all.replace(marker, "")
        if not stripped_all.strip():
            return "纯表情"

    if filters.get("skip_image_only") and msg.image_urls and not body:
        # 有图但去掉占位符后没有任何文字。注意纯表情包也会带图片 URL，
        # 但它在上一条已被处理；这里再排除一次，避免两个开关互相干扰。
        stripped_all = text
        for marker in ("[表情]", "[表情包]"):
            stripped_all = stripped_all.replace(marker, "")
        if not stripped_all.strip():
            return "纯表情"
        return "纯图片"

    if filters.get("skip_forward") and "[合并转发]" in text:
        return "合并转发"

    if filters.get("skip_record") and "[语音]" in text:
        return "语音"

    try:
        minimum = int(filters.get("min_text_length") or 0)
    except (TypeError, ValueError):
        minimum = 0
    # 只对「本来就有文字」的消息做长度判定。
    # 否则纯图片 / 纯表情（去掉占位符后 body 为空）会被顺带干掉 ——
    # 用户只是想过滤「嗯」「好的」这类短回复，却发现所有图片都没了，非常反直觉。
    # 图片和表情各自有专门的开关。
    if minimum > 0 and body and len(body) < minimum:
        return RELATED_ONLY if related else f"短于 {minimum} 字"

    return ""
