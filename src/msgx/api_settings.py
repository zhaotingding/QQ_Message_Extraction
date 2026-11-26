"""可导出的 API 设置。这里永远不包含密钥。"""
from __future__ import annotations

import math
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

DEFAULTS = {
    "account_label": "",
    "provider": "OpenAI 官方", "base_url": "https://api.openai.com/v1",
    "protocol": "responses", "model": "gpt-6-luna", "reasoning": "none",
    "service_tier": "flex",
    "context_tokens": 1050000, "max_output_tokens": 128000,
    "input_price": 0.10, "cached_price": 0.01, "output_price": 0.50,
    "currency": "USD", "usd_cny": 7.0,
    "long_context_threshold": 272000, "long_input_multiplier": 2.0,
    "long_output_multiplier": 1.5,
    "peak_multiplier": 1.0, "peak_windows_utc": "",
}


def endpoint(value: str) -> str:
    try:
        u = urlsplit(value.strip())
        if ("sk-" in value or any(c.isspace() for c in value.strip())
                or u.scheme != "https" or not u.hostname or u.username is not None
                or u.password is not None or u.query or u.fragment):
            raise ValueError
        port = u.port
        host = u.hostname.encode("idna").decode().lower()
        if ":" in host:
            host = f"[{host}]"
        netloc = host + (f":{port}" if port and port != 443 else "")
        return urlunsplit(("https", netloc, u.path.rstrip("/"), "", ""))
    except (ValueError, UnicodeError):
        raise ValueError("API 地址必须是 HTTPS 基础地址，不能包含账号、密钥、查询参数或片段") from None


def official_gpt62(base_url: str, model: str) -> bool:
    return (urlsplit(base_url).hostname == "api.openai.com"
            and re.fullmatch(r"gpt-6\.2-(?:sol|astra)(?:-\d{4}-\d{2}-\d{2})?", model) is not None)


class UnsupportedServiceTier(ValueError):
    """在本地识别出不兼容档位，尚未发送请求。"""


def check_service_tier(base_url: str, model: str, tier: str) -> None:
    if tier == "flex" and official_gpt62(base_url, model):
        raise UnsupportedServiceTier(f"OpenAI 官方 {model} 不支持 Flex。请在设置中选择 default（Standard）"
                                     "并保存，或选用支持 Flex 的模型。")


def validate(values: dict, *, stored: bool = False) -> dict:
    if not isinstance(values, dict):
        raise ValueError("API 配置必须是对象")
    if set(values) - set(DEFAULTS):
        raise ValueError("API 配置包含未知字段；密钥必须在程序中单独保存")
    out = {**DEFAULTS, **values}
    label = out["account_label"]
    if not isinstance(label, str) or len(label.strip()) > 64 or not all(c.isprintable() for c in label) or "sk-" in label.lower():
        raise ValueError("账户备注限 64 个可见字符，请填写自己辨认账户的名称")
    out["account_label"] = label.strip()
    out["base_url"] = endpoint(str(out["base_url"]))
    if "service_tier" not in values and urlsplit(out["base_url"]).hostname != "api.openai.com":
        out["service_tier"] = "default"
    if out["service_tier"] not in ("default", "flex"):
        raise ValueError("服务档位必须是 default（Standard）或 flex")
    for key in ("provider", "model"):
        text = str(out[key]).strip()
        if not text or len(text) > 100 or any(c in text for c in "\r\n") or "sk-" in text:
            raise ValueError("服务名称或模型名称无效，请勿填写密钥")
        out[key] = text
    # 旧档案必须能打开编辑；新保存的参数和每次新提交都校验组合，不静默改变费用。
    if not stored:
        check_service_tier(out["base_url"], out["model"], out["service_tier"])
    if out["protocol"] not in ("responses", "chat_completions"):
        raise ValueError("接口格式必须是 responses；旧 chat_completions 设置会迁移")
    out["protocol"] = "responses"  # 公开配置统一Responses；历史在途请求由LLM恢复原协议快照。
    if out["reasoning"] not in ("none", "low", "medium", "high", "xhigh", "max"):
        raise ValueError("思考强度无效")
    if out["currency"] not in ("USD", "CNY"):
        raise ValueError("计价币种必须是 USD 或 CNY")
    windows = str(out["peak_windows_utc"]).strip()
    if windows and not re.fullmatch(r"(?:[0-1]\d|2[0-3]):[0-5]\d-(?:[0-1]\d|2[0-3]):[0-5]\d(?:,(?:[0-1]\d|2[0-3]):[0-5]\d-(?:[0-1]\d|2[0-3]):[0-5]\d)*", windows):
        raise ValueError("高峰时段格式应为 HH:MM-HH:MM，多个时段用英文逗号分隔")
    out["peak_windows_utc"] = windows
    try:
        for key in ("context_tokens", "max_output_tokens", "long_context_threshold"):
            out[key] = int(out[key])
            if out[key] < (0 if key == "long_context_threshold" else 1):
                raise ValueError
        for key in ("input_price", "cached_price", "output_price", "usd_cny", "long_input_multiplier", "long_output_multiplier", "peak_multiplier"):
            out[key] = float(out[key])
            if not math.isfinite(out[key]) or out[key] < 0 or (key not in ("input_price", "cached_price", "output_price") and out[key] == 0):
                raise ValueError
        if out["max_output_tokens"] >= out["context_tokens"]:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Token 上限、费率或汇率无效；输出上限必须小于上下文") from None
    return out


def apply(cfg: dict, values: dict) -> dict:
    profile = validate(values, stored=True)
    out = dict(cfg)
    out["api"] = profile
    out["llm"] = {**cfg["llm"], "base_url": profile["base_url"], "model": profile["model"],
                  "vision_model": profile["model"], "protocol": profile["protocol"],
                  "peak_multiplier": profile["peak_multiplier"], "peak_windows_utc": profile["peak_windows_utc"],
                  "api_key": "", "api_key_env": "", "credential_store": True}
    return out


def deepseek_profile(llm: dict) -> dict:
    """只迁移旧配置的公开参数，不读取或复制旧密钥。"""
    return validate({**DEFAULTS, "provider": "DeepSeek", "base_url": llm["base_url"],
                     "model": llm["model"], "protocol": "responses", "service_tier": "default",
                     "context_tokens": 1000000, "max_output_tokens": 393216, "currency": "CNY",
                     "input_price": llm["price_cache_miss_cny_per_mtok"],
                     "cached_price": llm["price_cache_hit_cny_per_mtok"],
                     "output_price": llm["price_output_cny_per_mtok"], "long_context_threshold": 0,
                     "peak_multiplier": llm.get("peak_multiplier", 2), "peak_windows_utc": llm.get("peak_windows_utc", ""),
                     "long_input_multiplier": 1, "long_output_multiplier": 1})


def catalog(cfg: dict, prefs: dict) -> tuple[dict, str]:
    from .config import DEFAULTS as CONFIG_DEFAULTS
    profiles = {"openai": dict(DEFAULTS), "deepseek": deepseek_profile(CONFIG_DEFAULTS["llm"])}
    profiles.update(cfg.get("api_profiles", {}))
    removed = prefs.get("deleted_api_profiles", [])  # 删除内置或主配置预设后，不在下次加载时重新补回。
    if not isinstance(removed, list) or any(not isinstance(name, str) or not name.isidentifier() or len(name) > 64 for name in removed):
        raise ValueError("已删除 API 配置列表无效")
    for name in removed:
        profiles.pop(name, None)
    saved = prefs.get("api_profiles")
    if saved is not None:
        if not isinstance(saved, dict) or not saved:
            raise ValueError("API 配置列表无效")
        profiles.update({name: profile for name, profile in saved.items() if name not in removed})
    elif "api" in prefs:
        # 兼容初版 0.7.0 的单配置；自定义地址也原样保留。
        profiles["openai"] = prefs["api"]
    profiles = {name: validate(value, stored=True) for name, value in profiles.items()}
    if not profiles:
        raise ValueError("至少需要保留一个 API 配置")
    if any(not valid_profile_id(name) for name in profiles):
        raise ValueError("API 配置标识无效")
    active = prefs.get("active_api_profile", cfg.get("active_api_profile", "openai"))
    if active in removed:
        active = next(iter(profiles))  # 旧主配置仍引用已删预设时，使用保留下来的首项；UI删除会明确保存新绑定。
    if active not in profiles:
        raise ValueError("所选 API 配置不存在")
    return profiles, active


def valid_profile_id(name) -> bool:
    return isinstance(name, str) and name.isidentifier() and len(name) <= 64


def _credential_ref(profile_id: str, base_url: str) -> dict:
    from .credentials import target_name

    if not valid_profile_id(profile_id):
        raise ValueError("API 档案标识无效")
    return {"store": "windows_credential_manager", "target": target_name(base_url, profile_id)}


def export_document(profiles: dict, profile_id: str, values: dict) -> dict:
    """只传公开参数和凭据引用；有已保存密钥时附上可核对的短指纹。"""
    from . import credentials

    profile = validate(values)
    ref = _credential_ref(profile_id, profile["base_url"])
    saved = profiles.get(profile_id)
    if not saved or any(profile[field] != saved.get(field, "") for field in ("account_label", "base_url")):
        raise ValueError("请先保存该档案的账户备注和 API 地址，再导出凭据引用")
    document = {"profile_id": profile_id, **profile, "credential_ref": ref}
    try:
        key = credentials.read(profile["base_url"], profile_id=profile_id)
    except credentials.CredentialError:
        # 公开参数和定位信息始终可导出。仅在本机能读取该条目时附上指纹。
        return document
    if key:
        ref["fingerprint"] = credentials.fingerprint(key)
    return document


def import_document(document: dict) -> dict:
    if not isinstance(document, dict):
        raise ValueError("API 配置必须是对象")
    profile = validate({k: v for k, v in document.items() if k not in ("profile_id", "credential_ref")})
    legacy = "profile_id" not in document and "credential_ref" not in document
    # 旧文件无法证明来自哪个账户。独立草稿避免把当前用户另一个同地址密钥套进来。
    ident = "import_" + uuid4().hex[:16] if legacy else document.get("profile_id")
    ref = _credential_ref(ident, profile["base_url"])
    supplied = document.get("credential_ref", {})
    if not isinstance(supplied, dict):
        raise ValueError("凭据引用必须包含存储方式与目标")
    supplied = dict(supplied)
    fingerprint = supplied.pop("fingerprint", "")
    if not isinstance(fingerprint, str) or fingerprint and not re.fullmatch(r"[a-f0-9]{12}", fingerprint):
        raise ValueError("密钥指纹格式无效")
    if not legacy and supplied != ref:
        raise ValueError("凭据引用与档案标识或完整 API 地址不一致，请重新导出该档案")
    return {"id": ident, "profile": profile, "target": ref["target"], "fingerprint": fingerprint, "legacy": legacy}


def restored_profile(profiles: dict, ident: str, values: dict, fingerprint: str = "") -> dict:
    """校验要保存的参数及实际凭据身份；同名的其他账户或接口须另建档案。"""
    incoming = validate(values)
    if not valid_profile_id(ident):
        raise ValueError("API 档案标识无效")
    existing = profiles.get(ident)
    if existing:
        if not incoming["account_label"]:
            incoming["account_label"] = existing["account_label"]
        other_account = existing["account_label"] and existing["account_label"] != incoming["account_label"]
        if existing["base_url"] != incoming["base_url"] or other_account:
            raise ValueError(f"本机档案 [{ident}] 已用于另一地址或账户。请核对归属，或用「以当前参数新增」单独保存")
    if fingerprint:
        from . import credentials
        local = credentials.fingerprint(credentials.read(incoming["base_url"], profile_id=ident))
        if local and local != fingerprint:
            raise ValueError(f"档案 [{ident}] 的本机密钥指纹 {local} 与导出时不同。请核对该账户，或「以当前参数新增」并单独设置密钥")
    return incoming
