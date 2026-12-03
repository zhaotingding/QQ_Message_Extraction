"""界面冒烟测试。

`python -m compileall` 只能查语法，查不出「控件绑错变量」「布局参数冲突」
「属性名写错」这类只在运行时才暴露的问题 —— 而那恰恰是界面最常见的故障。
本测试会真正构建全部控件、走一遍取值逻辑、再用假数据刷新显示。

仅在临时目录写日志、偏好和合成图片，不启动真实服务或访问凭据。
需要 tkinter。若当前解释器没有 tkinter，会明确提示而不是直接报错。
"""
from __future__ import annotations

import sys
import os
import atexit
import copy
import json
import time
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from types import SimpleNamespace

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ / "src"))

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    print("当前 Python 解释器不带 tkinter，无法运行界面测试。")
    print(f"  解释器：{sys.executable}")
    print("  说明：python.org 的官方安装版自带 tkinter；某些精简发行版不带。")
    raise SystemExit(1)

resources = ExitStack()  # 统一回收临时目录、窗口与补丁，包括断言中途失败。
atexit.register(resources.close)
TEST_ROOT = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="msgx-gui-")))
resources.enter_context(patch.dict(os.environ, {
    "MSGX_ROOT": str(TEST_ROOT),  # 模块导入前隔离根目录，日志和 VBS 都写入测试目录。
    "MSGX_PREFS": str(TEST_ROOT / ".ui" / "preferences.yaml"),
    "NAPCAT_HOME": "",
}))
(TEST_ROOT / "config.yaml").write_bytes((PROJ / "config.yaml").read_bytes())

from msgx import prefs, yaml_config
from msgx.gui import App  # noqa: E402
from msgx import napcat as N
from msgx.config import load

test_config = load(TEST_ROOT / "config.yaml")  # 读取公共默认值，数据与协议端路径单独隔离。
test_config["app"]["db_path"] = str(TEST_ROOT / "history.db")
test_config["napcat"]["dir"] = str(TEST_ROOT / "nonexistent-napcat")
test_config["onebot"].update(http_port=1, ws_port=1)
resources.enter_context(patch("msgx.gui.load", side_effect=lambda *args: copy.deepcopy(test_config)))

# 测试界面不得接触用户的真实凭据存储。
for method in ("read", "save", "delete"):
    resources.enter_context(patch(f"msgx.ui.settings.credentials.{method}", return_value=""))
resources.enter_context(patch("msgx.local_client.urllib.request.build_opener",
                              side_effect=AssertionError("测试禁止真实网络请求")))

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail else ""))
    if not ok:
        fails.append(name)


print("=== 构建界面 ===")
root = tk.Tk()


def close_root() -> None:
    for callback in root.tk.call("after", "info"):
        root.after_cancel(callback)  # 先撤销刷新，再销毁窗口和临时文件。
    root.destroy()


resources.callback(close_root)
# 用默认偏好验证界面，避免本机自定义发言人、API 和所选页面改变测试预期。
with patch("msgx.gui.prefs_mod.load", return_value=copy.deepcopy(prefs.DEFAULTS)), \
        patch("msgx.gui.prefs_mod.load_raw", return_value={}):
    app = App(root)
app.prefs["qq_account"] = "123"
app.v_qq_account.set("123")
root.update()  # 强制完成一次几何计算，布局错误会在这时抛出
print("  界面构建完成，无异常")

print("\n=== 控件取值 ===")
chars = app.v_summary_chars.get()
check("摘要目标字数可读", chars.isdigit(), f"值={chars!r}")
prompt = app.txt_summary_prompt.get("1.0", "end").strip()
check("摘要提示词已填充", bool(prompt), f"{len(prompt)} 字符")
check("不再提供自动摘要与热点设置", not hasattr(app, "v_interval") and not hasattr(app, "txt_keywords"))
check("群列表已加载", isinstance(app._group_ids, list), f"{len(app._group_ids)} 个群")

data = app._collect()
check("_collect 可执行", isinstance(data, dict))
check(
    "filters 键完整",
    set(data.get("filters", {})) == {
        "skip_face_only", "skip_image_only", "skip_forward", "skip_record", "min_text_length", "blocked_senders"
    },
    str(sorted(data.get("filters", {}))),
)
check("保存内容不含辅助键", "skip_min" not in data.get("filters", {}))

check("默认发言人名单", data["filters"]["blocked_senders"] == ["Q群管家", "智能客服"])
app.v_blocked_sender.set(" 自定义客服 ")
app._add_blocked_sender()
app.v_blocked_sender.set("自定义客服")
app._add_blocked_sender()
app.v_blocked_sender.set("   ")
app._add_blocked_sender()
check("新增发言人去空白并避免重复", app._collect()["filters"]["blocked_senders"] == ["Q群管家", "智能客服", "自定义客服"])
app.lst_blocked_senders.selection_set(0, "end")
app._remove_blocked_senders()
check("允许删除全部发言人", app._collect()["filters"]["blocked_senders"] == [])
app._load_into_widgets()
check("重新加载恢复保存的名单", app.lst_blocked_senders.get(0, "end") == ("Q群管家", "智能客服"))

print("\n=== 失败摘要确认恢复（无网络） ===")
_retry_job = dict(kind="daily", start_date="2026-10-03", end_date="2026-10-04",
                  state="blocked", updated_at=100, error="结果未知")
_retry_proc = app.proc
app.service.proc = object()
app._apply_summary_schedule({"summary_schedule": {**_retry_job, "failures": [_retry_job]}})
check("失败状态显示具体日期", "2026-10-03 — 2026-10-04" in app.v_summary_schedule.get())
check("补生成列表显示具体失败任务", "2026-10-03" in app.cb_summary_retry.get())
with patch("msgx.gui.messagebox.askyesno", return_value=False), patch("threading.Thread") as _thread:
    app.retry_summary()
    check("取消确认不提交请求", not _thread.called and not app._summary_retry_busy)
_retry_response = MagicMock()
_retry_response.__enter__.return_value.read.return_value = b'{"ok":true,"state":"pending"}'
_retry_opener = Mock()
_retry_opener.open.return_value = _retry_response
with patch("msgx.gui.messagebox.askyesno", return_value=True), \
        patch("msgx.local_client.urllib.request.build_opener", return_value=_retry_opener), \
        patch("threading.Thread", side_effect=lambda target, daemon: SimpleNamespace(start=target)):
    app.retry_summary()
    app.retry_summary()
    check("提交期间连续点击只发一次", _retry_opener.open.call_count == 1)
    _request = _retry_opener.open.call_args.args[0]
    check("确认绑定日期与失败版本", json.loads(_request.data) == {
        "kind": "daily", "start_date": "2026-10-03", "end_date": "2026-10-04", "updated_at": 100, "confirmed": True})
app._dispatch_event("summary_retry_done", (app.proc, {"ok": True, "state": "pending"}))
check("队列确认不冒充生成成功", "队列" in app.status.get() and not app._summary_retry_busy)
_missing_job = {**app._summary_retry_jobs[0], "recovery_action": "missing"}
app._apply_summary_retry_jobs([_missing_job])
check("已确认响应丢失分别提供查询与重新生成", app.btn_summary_retry.cget("text") == "查询原结果"
      and bool(app.btn_summary_regenerate.winfo_manager()))
with patch("msgx.gui.messagebox.askyesno", return_value=False), patch("threading.Thread") as _thread:
    app.retry_summary(regenerate=True)
    check("取消重新生成保留原任务", not _thread.called and not app._summary_retry_busy)
with patch("msgx.gui.messagebox.askyesno", return_value=True), \
        patch("msgx.local_client.urllib.request.build_opener", return_value=_retry_opener), \
        patch("threading.Thread", side_effect=lambda target, daemon: SimpleNamespace(start=target)):
    app.retry_summary(regenerate=True)
    _missing_request = _retry_opener.open.call_args.args[0]
    check("重新生成使用独立端点并绑定同一失败版本", _missing_request.full_url.endswith("/summary/regenerate")
          and json.loads(_missing_request.data)["updated_at"] == _missing_job["updated_at"])
app._dispatch_event("summary_retry_done", (app.proc, {"ok": True, "state": "pending"}))
app._apply_summary_retry_jobs([])
check("无失败任务隐藏补生成行", not app.summary_retry_row.winfo_manager())
app.service.proc = _retry_proc

print("\n=== 设置页可滚动（窗口矮时「保存设置」不再被切掉）===")
allw: list = []


def walk_all(w) -> None:
    for c in w.winfo_children():
        allw.append(c)
        walk_all(c)


walk_all(root)
canvases = [w for w in allw if isinstance(w, tk.Canvas)]
check("设置页有滚动容器", len(canvases) >= 1, f"{len(canvases)} 个 Canvas")
check("滚动容器已设滚动区域", bool(canvases and canvases[0].cget("scrollregion")),
      str(canvases[0].cget("scrollregion")) if canvases else "")
wheel_bound = [w for w in allw if w.bind("<MouseWheel>") and not isinstance(w, (tk.Text, tk.Listbox))]
check("滚轮已绑到设置页控件上", len(wheel_bound) >= 5, f"{len(wheel_bound)} 个控件")
buttons = [str(w.cget("text")) for w in allw if isinstance(w, ttk.Button)]
check("移除所有手动摘要按钮", not any(label in buttons for label in ("生成摘要", "生成最新摘要", "重新生成", "查看摘要")), str(buttons))
# 手动摘要用自然日日期范围，已有日报可以查看或明确选择重新生成。
check("不再有说不清范围的『全量重做』", not any("全量" in b for b in buttons), str(buttons))
check("保留强制重启并移除自动登录入口", "强制重启" in buttons and "自动登录" not in buttons
      and "启动协议端(NapCat)" not in buttons, str(buttons))
# v0.5.4：群列表是历次登录的并集，换过账号就会混进别的账号的群，得有个清理入口。
check("有「只保留当前账号的群」按钮",
      any("只保留当前账号" in b for b in buttons), str(buttons))
check("手动日期与生成入口彻底移除", not any(hasattr(app, name) for name in (
      "v_summary_start", "v_summary_end", "btn_summary", "btn_regenerate", "summary_now", "summary_by_date", "refresh_summary_days")))
check("自动日报周报月报计划和倍数字数可见", all(text in app.v_summary_schedule_desc.get()
      for text in ("00:00", "周一", "每月1日", "2D", "3D")))
_schedule_reports = {
    kind: {"id": index, "kind": kind, "window_start": 1790265600, "window_end": 1790352000,
           "created_at": 1790352030, "chars": 2000 * index, "status": "done"}
    for index, kind in enumerate(("daily", "weekly", "monthly"), 1)
}
_before_schedule_tab = app.nb.select()
with patch.object(app, "refresh_report_history") as _refresh_reports:
    app._apply_health({"latest_reports": _schedule_reports, "summary_schedule": {
        "state": "running", "kind": "weekly", "message": "正在汇总上周日报",
        "next_runs": {"daily": "2026-09-29T00:00:00+08:00", "weekly": "2026-10-05T00:00:00+08:00",
                      "monthly": "2026-10-01T00:00:00+08:00"}},
        "summary_progress": {"state": "running", "message": "正在接收结果"}})
    check("三类最近报告均显示完整窗口和字数", all("2026-09-25 00:00 — 2026-09-26 00:00" in value.get()
          and "已完成" in value.get() for value in app.v_latest_reports.values())
          and "6000 字" in app.v_latest_reports["monthly"].get())
    check("自动调度进度和下次北京时间可见", "周报：正在生成" in app.v_summary_schedule.get()
          and "正在接收结果" in app.v_summary_schedule.get()
          and "周报 10-05 00:00" in app.v_summary_next.get()
          and "月报 10-01 00:00" in app.v_summary_next.get())
    check("新自动报告只刷新列表不切换阅读页", _refresh_reports.call_count == 1
          and app.nb.select() == _before_schedule_tab)
    app._apply_summary_schedule({"summary_schedule":{"state":"running","kind":"weekly","awaiting_response":True,
                                "message":"后台请求已受理，正在查询原响应"},
                                "summary_progress":{"state":"running","message":"正在一次提交全部消息"}})
    check("已受理的摘要只显示取回进度", "查询原响应" in app.v_summary_schedule.get()
          and "提交全部消息" not in app.v_summary_schedule.get())
    app._apply_health({"latest_reports": _schedule_reports, "summary_schedule": {
        "state": "failed", "kind": "monthly", "message": "缺少来源日报，请查看日志"}})
    check("相同报告不重复刷新且失败原因可见", _refresh_reports.call_count == 1
          and "任务失败" in app.v_summary_schedule.get() and "缺少来源日报" in app.v_summary_schedule.get())

print("\n=== 实时消息页（v0.5.0：替代 NapCat 的 CMD 黑框）===")
nb = app.nb
check("有实时消息标签页", any(str(nb.tab(i, "text")) == "实时消息" for i in range(nb.index("end"))),
      str([str(nb.tab(i, "text")) for i in range(nb.index("end"))]))
check("实时消息表格列齐全",
      list(app.rt["columns"]) == ["time", "group", "who", "text", "state", "image", "recognize", "include", "account"],
      str(list(app.rt["columns"])))
check("内容筛选默认显示全部消息", app.v_rt_filter.get() == "全部消息")
check("实时消息默认请求200条", app.v_rt_limit.get() == "200" and app._rt_limit == 200)
old_proc = app.proc
app.service.proc = object()
app.v_rt_filter.set("仅看图片")
with patch("threading.Thread") as thread:
    app.refresh_messages()
    check("仅看图片筛选发送到服务端查询", thread.call_args.kwargs["args"] == (200, True, "", app.proc, app._activity_request_key(), False))
app._rt_busy = False
app.service.proc = old_proc
app.v_rt_filter.set("全部消息")
app._render_messages(None)
check("拉取失败时给出说明", "失败" in app.v_rt_status.get(), app.v_rt_status.get())
app._render_messages([
    {"id": 2, "ts": 1700000000, "group_id": "g1", "group_name": "AI 群", "sender_name": "小明",
     "text": "第二条", "media_state": "none", "vision_state": "", "at_me": 1},
    {"id": 1, "ts": 1699999900, "group_id": "g2", "group_name": "", "sender_name": "小红",
     "text": "[图片]", "media_state": "done", "vision_state": "failed", "at_me": 0,
     "ocr_text": "报错截图", "vision_text": "", "has_media": 1, "include_vision": 1,
     "media_path": str(PROJ / "README.md"), "image_id": 1},
])
rows = app.rt.get_children()
check("消息渲染成行", len(rows) == 2, str(len(rows)))
vals = [app.rt.item(r, "values") for r in rows]
check("按新的在前排序（列表顺序即服务返回顺序）", vals[0][3] == "第二条", str(vals[0]))
check("图片占位后显示已有 OCR 预览", vals[1][3] == "[图片] OCR:报错截图", str(vals[1]))
check("被 @ 的行按普通消息呈现", "atme" not in app.rt.item(rows[0], "tags"), str(app.rt.item(rows[0], "tags")))
check("语义失败的行有专属标记", "failed" in app.rt.item(rows[1], "tags"), str(app.rt.item(rows[1], "tags")))
check("保留原图、识别和纳入摘要操作", vals[1][5] == "打开" and vals[1][6] == "□ 识别"
      and vals[1][7] == "☑", str(vals[1]))
event = SimpleNamespace(x=1, y=1)
with patch.object(app.rt, "identify_row", return_value="1"), patch.object(app.rt, "identify_column", return_value="#6"), \
        patch("msgx.gui.open_path") as opened:
    app._on_rt_click(event)
    check("点击图片链接打开当前行文件", opened.call_count == 1)
# 完整 OCR、逐图详情与识别操作由 test_realtime_gui 专项验证。

print("\n=== 图片状态标注 ===")
labels = [  # 输入逐项检查；错误地返回相同标签也不能覆盖另一个用例。
    ({"media_state": "none"}, "—"),
    ({"media_state": "pending"}, "待处理"),
    ({"media_state": "failed"}, "下载失败"),
    ({"media_state": "done", "vision_state": "failed"}, "图片未识别"),
    ({"media_state": "done", "vision_state": "rejected"}, "请求被拒绝"),
    ({"media_state": "done", "vision_state": "skipped", "ocr_text": "旧记录文字"}, "仅 OCR"),
    ({"media_state": "done", "vision_state": "skipped"}, "已跳过"),
    ({"media_state": "done", "vision_state": "ok"}, "完成"),
]
for message, want in labels:
    got = app._media_label(message)
    check(f"状态 {want}", got == want, got)

print("\n=== 显示刷新（用假数据）===")
app._apply_health(None)
check("服务未响应时不误报 QQ 掉线", "消息服务未响应" in app.v_peer.get() and "QQ 状态未知" in app.v_peer.get(), app.v_peer.get())

app._apply_health({
    "ok": True,
    "ws_peers": ["127.0.0.1"],
    "counters": {"received": 5, "filtered": 2},
    "stats": {"messages": 33, "vision_failed": 4, "vision_retry": 3},
    "spent_today_cny": 0.0286,
    "budget_cny": 10.0,
    "llm_available": True,
    "vision_enabled": True,
})
check("协议端显示已连接", "已连接" in app.v_peer.get(), app.v_peer.get())
check("入库数显示", "33" in app.v_stored.get(), app.v_stored.get())
check("过滤数显示", "2" in app.v_stored.get(), app.v_stored.get())
check("花费显示（无账单快照时标明是估算）", "估算" in app.v_cost.get(), app.v_cost.get())
check("模型状态仅说明已配置和手动解析已开启", app.v_llm.get() == "已配置 · 手动图片解析已开启", app.v_llm.get())
app._apply_health({"llm_available": True, "vision_enabled": False})
check("图片解析关闭时状态准确", app.v_llm.get() == "已配置 · 图片解析 API 已关闭", app.v_llm.get())
check("运行状态不再展示图片语义失败计数", not hasattr(app, "v_vision"))

print("\n=== 账单显示（平台真实数据 vs 本地估算）===")
app._apply_health({
    "ok": True, "ws_peers": [], "counters": {}, "stats": {},
    "spent_today_cny": 0.47, "budget_cny": 10,
    "llm_available": True, "vision_enabled": True,
    "billing": {
        "source": "platform", "today_cny": 1.107, "total_cny": 3.5, "currency": "CNY",
        "from_day": "2026-09-18", "platform_error": "",
        "balance": {"ok": True, "total": 16.02, "error": ""},
    },
})
check("今日花费用平台值", "1.11" in app.v_cost.get() and "平台" in app.v_cost.get(), app.v_cost.get())
check("累计花费在今日花费相邻位并标出起点", "3.50" in app.v_total.get() and "2026-09-18" in app.v_total.get(),
      app.v_total.get())
check("余额显示", "16.02" in app.v_balance.get(), app.v_balance.get())

app._apply_billing({
    "source": "estimate", "today_cny": 0.47, "total_cny": 0.47,
    "platform_error": "未配置 platform_token，只能显示本地估算",
    "balance": {"ok": False, "total": 0, "error": "未配置 API Key"},
})
check("拿不到平台数据时标注估算", "估算" in app.v_cost.get(), app.v_cost.get())
check("拿不到余额时说明原因而不是留空", "API Key" in app.v_balance.get(), app.v_balance.get())
check("抓取失败原因呈现在状态栏", "platform_token" in app.status.get(), app.status.get())

# v0.5.1 差值法：没有 platform_token 时，日/累计应是**真实值**而不是估算。
# 这是用户直接质疑过的那句「只能显示本地估算」——它当时说得太满。
print("\n=== 账单显示：余额差值法（v0.5.1）===")
_TODAY_FROM = int(time.time()) - 6 * 3600     # 今天 6 小时前 = 覆盖起点
_TOTAL_FROM = int(time.time()) - 3 * 86400    # 累计从 3 天前开始
app._apply_billing({
    "source": "balance_diff", "today_source": "balance_diff", "total_source": "balance_diff",
    "today_cny": 0.64, "total_cny": 0.66,
    "platform_error": "未配置 platform_token（消费明细拿不到；今日/累计已改用余额差值推算）",
    "balance_diff": {
        "today_cny": 0.64, "total_cny": 0.66, "enough": True, "today_enough": True,
        "points": 37, "resolution": 0.01,
        "today_from": _TODAY_FROM, "total_from": _TOTAL_FROM,
    },
    "balance": {"ok": True, "total": 15.83, "error": ""},
})
check("今日花费用余额差值口径", "0.64" in app.v_cost.get() and "余额差值" in app.v_cost.get(),
      app.v_cost.get())
check("不再标成「估算」", "估算" not in app.v_cost.get(), app.v_cost.get())
check("起点不是 00:00 时标出「自 HH:MM 起」（否则半天会被当成一整天）",
      "自" in app.v_cost.get(), app.v_cost.get())
check("累计花费同样标余额差值并给出起点日期",
      "0.66" in app.v_total.get() and "自" in app.v_total.get(), app.v_total.get())
check("状态栏说清「明细没取到但日/累计是真实的」（不再一杆子打成都估算）",
      "余额差值" in app.status.get() and "明细" in app.status.get(), app.status.get())
check("状态栏给出读数个数（便于判断可信度）", "37" in app.status.get(), app.status.get())

# 刚装上的时候读数不够两个：今日必须老实回落到估算，累计若够则仍可显示真实。
app._apply_billing({
    "source": "balance_diff", "today_source": "estimate", "total_source": "balance_diff",
    "today_cny": 0.12, "total_cny": 0.66,
    "platform_error": "未配置 platform_token",
    "balance_diff": {
        "today_cny": 0.0, "total_cny": 0.66, "enough": True, "today_enough": False,
        "points": 9, "resolution": 0.01, "today_from": 0, "total_from": _TOTAL_FROM,
    },
    "balance": {"ok": True, "total": 15.83, "error": ""},
})
check("今日读数不够时今日单独回落估算（两个数字各标各的口径）",
      "估算" in app.v_cost.get() and "余额差值" in app.v_total.get(),
      f"{app.v_cost.get()} | {app.v_total.get()}")

# 累计的起点之前没有读数，那段只能用估算补齐 —— 此时整个数字是「真实 + 估算」，
# 不能再标成纯「余额差值」（这是同一类"说得太满"的错误）。
app._apply_billing({
    "source": "balance_diff", "today_source": "balance_diff", "total_source": "balance_diff",
    "today_cny": 0.64, "total_cny": 0.99,
    "platform_error": "未配置 platform_token",
    "balance_diff": {
        "today_cny": 0.64, "total_cny": 0.24, "enough": True, "today_enough": True,
        "today_full_day": True, "points": 37, "resolution": 0.01,
        "today_from": _TODAY_FROM, "total_from": _TOTAL_FROM,
        "prior_est_cny": 0.75, "mixed": True, "from_day": "2026-09-17",
    },
    "balance": {"ok": True, "total": 15.83, "error": ""},
})
check("累计由真实+估算拼成时标明「差值+估算」",
      "差值+估算" in app.v_total.get(), app.v_total.get())
check("今日是完整的差值口径时不带 mixed 标",
      "余额差值" in app.v_cost.get(), app.v_cost.get())
check("状态栏交代「起点之前用估算补齐」并给出金额",
      "补齐" in app.status.get() and "0.75" in app.status.get(), app.status.get())

app._apply_billing({
    "source": "estimate", "today_source": "estimate", "total_source": "estimate",
    "today_cny": 0.47, "total_cny": 0.47,
    "platform_error": "未配置 platform_token，只能显示本地估算",
    "balance_diff": {"enough": False, "points": 1, "resolution": 0.01},
    "balance": {"ok": False, "total": 0, "error": "未配置 API Key"},
})

# 无 API Key 时不能崩，且要给出可理解的说明
app._apply_health({
    "ok": True, "ws_peers": [], "counters": {}, "stats": {},
    "spent_today_cny": 0, "budget_cny": 10,
    "llm_available": False, "vision_enabled": False,
})
# 文案要既点明「未连接」，又说清缺的是协议端 NapCat —— 只说「未连接」用户不知道下一步做什么
peer_txt = app.v_peer.get()
check(
    "未连协议端时提示准确",
    "未连接" in peer_txt and ("NapCat" in peer_txt or "协议端" in peer_txt),
    peer_txt,
)
check("无 API Key 时提示准确", "不生成摘要或解析图片" in app.v_llm.get(), app.v_llm.get())

print("\n=== 协议端启动脚本解析 ===")
app.cfg["napcat"] = {"start_script": ""}
check("未配置 start_script 时返回 None", app.napcat_script() is None, str(app.napcat_script()))
app.cfg["napcat"] = {"start_script": "tools/whatever.bat"}
check(
    "相对路径拼到项目根",
    app.napcat_script() == TEST_ROOT / "tools" / "whatever.bat",
    str(app.napcat_script()),
)
app.cfg["napcat"] = {"start_script": r"D:\App\NapCat\start-napcat.bat"}
check(
    "绝对路径原样返回",
    app.napcat_script() == Path(r"D:\App\NapCat\start-napcat.bat"),
    str(app.napcat_script()),
)
# v0.5.7：启动器能自动找到目录时，GUI 必须监听同一个目录。
app.cfg["napcat"] = {"dir": ""}
with patch("msgx.ui.login.napcat_mod.resolve_dir", return_value=Path("D:/App/NapCat")):
    check("未填目录时复用启动器自动发现结果", app.napcat_dir() == Path("D:/App/NapCat"))
with patch("msgx.ui.login.napcat_mod.resolve_dir", return_value=None):
    check("启动器也找不到目录时返回 None", app.napcat_dir() is None)
app.cfg["napcat"] = {"dir": "NapCat"}
app.prefs["napcat_dir"] = "NapCat"
check("相对目录拼到项目根", app.napcat_dir() == TEST_ROOT / "NapCat", str(app.napcat_dir()))
app.cfg["napcat"] = {"dir": r"D:\App\NapCat"}
app.prefs["napcat_dir"] = r"D:\App\NapCat"
check(
    "绝对目录原样返回",
    app.napcat_dir() == Path(r"D:\App\NapCat"),
    str(app.napcat_dir()),
)
app.prefs.pop("napcat_dir", None)  # 后续旧配置入口回归不携带本机设置覆盖。

print("\n=== 日志区 ===")
app._log_ui("测试日志行\n")
check("日志可写入", "测试日志行" in app.log.get("1.0", "end"))

print("\n=== 日志按行上色（v0.5.5）===")
# 用户的原话：「正常状态时白色，一旦进入连接状态收听消息就变成绿色，
# 一旦出现问题就是红色」。这是可解释的关键词规则，不是猜 —— 每条都得锁死。
check("WARNING ⇒ 红", App._log_tag("10:49:31 WARNING msgx.pipeline 协议端已断开超过 60s") == "warn")
check("「失败」⇒ 红", App._log_tag("[界面] 启动协议端失败：xxx") == "warn")
check("「消息不再入库」⇒ 红（哪怕行里也有『入库』）",
      App._log_tag("10:49:31 WARNING msgx.pipeline 消息不再入库") == "warn")
check("协议端已连入 ⇒ 绿", App._log_tag("10:48:35 INFO msgx.napcat 协议端已连入（账号 123）") == "good")
check("普通 INFO ⇒ 白", App._log_tag("10:48:35 INFO msgx.media 正在检查待处理图片") == "")
check("API 返回内容摘要为绿，即使识别文字含有错误字样",
      App._log_tag("10:48:35 INFO msgx.llm API 内容摘要 · 图片理解 · 程序错误截图") == "good")
check("界面提示提到「已连接」不染绿（那是提示，不是事件）",
      App._log_tag("[界面] 连上后「协议端(NapCat)」会自己变成「已连接」") == "")
check("先判红再判绿：同一行两个词都出现时红压过绿",
      App._log_tag("10:00:00 INFO msgx 入库失败") == "warn")
app._log_ui("10:48:35 INFO msgx.napcat 协议端已连入（账号 123）\n")
app._log_ui("10:49:31 WARNING msgx.pipeline 消息不再入库\n")
tags = [t for t in app.log.tag_names()]
check("Text 控件注册了 warn/good 两个 tag", {"warn", "good"} <= set(tags), str(tags))

print("\n=== v0.5.8：成功事件统一标绿 ===")
for line in (
    "17:07:31 INFO msgx 消息萃取服务已启动",
    "17:07:33 INFO msgx.pipeline 已从协议端拉取群列表：7 个群",
    "17:09:56 INFO msgx.summarize 全量纪要 已生成（1632 条消息）",
    "[界面] 按范围重做（近 1 天）已生成，详见 data/reports/",
    "17:07:51 INFO msgx.pipeline 账单快照（balance_diff）：今日 0.1 CNY",
    "17:07:31 INFO msgx.media OCR 引擎就绪: rapidocr",
    "[界面] 请求成功：已保存设置",
    "17:07:31 INFO msgx.llm 请求完成 HTTP 200",
):
    check("成功为绿：" + line, App._log_tag(line) == "good")
for line in (
    "[界面] 正在请求生成最新摘要…",
    "[界面] 已请求启动 NapCat，请在登录成功后继续",
    "17:07:31 INFO msgx 停止信号文件: D:/stop.signal",
    "17:07:31 INFO msgx 等待接收消息，入库前按规则过滤",
    "17:07:31 INFO msgx.pipeline 已把 11 张上次下载失败的图片重新排入处理队列",
):
    check("普通运行为白：" + line, App._log_tag(line) == "")
for line in (
    "17:07:31 WARNING msgx 请求成功但内容校验失败",
    "[界面] 请求未成功",
    "[界面] 生成完成但文件写入失败",
):
    check("失败仍为红：" + line, App._log_tag(line) == "warn")
_success_line = "[界面] 颜色验证：纪要已生成"
app._log_ui(_success_line + "\n")
_success_index = app.log.search(_success_line, "1.0", stopindex="end")
check("实际日志控件为成功行应用绿色标签", "good" in app.log.tag_names(_success_index))

print("\n=== 日志切换（v0.5.5：服务/协议端日志在主界面切，不再弹窗）===")
check("有日志来源下拉", list(app.cb_log_src.cget("values")) == ["服务日志", "协议端日志"],
      str(list(app.cb_log_src.cget("values"))))
check("有两块文本区（切换不清空历史）", app.log is not None and app.alt_log is not None)
root.update()
check("默认显示服务日志、协议端日志隐藏",
      app.log.winfo_ismapped() and not app.alt_log.winfo_ismapped(),
      f"mapped={app.log.winfo_ismapped()}/{app.alt_log.winfo_ismapped()}")
check("没有弹窗式「协议端日志」按钮了",
      not any("协议端日志" in b for b in buttons), str(buttons))
app.v_log_src.set("协议端日志")
app._switch_log_source()
root.update()
check("切到协议端日志：两块文本区换位",
      app.alt_log.winfo_ismapped() and not app.log.winfo_ismapped(),
      f"mapped={app.log.winfo_ismapped()}/{app.alt_log.winfo_ismapped()}")
app.v_log_src.set("服务日志")
app._switch_log_source()
root.update()
check("切回服务日志：内容还在（没有被清屏）",
      "测试日志行" in app.log.get("1.0", "end"))

data2 = app._collect()
check("已移除无效的协议端窗口开关", not hasattr(app, "v_napcat_hidden"))
check("旧账单凭据控件已移除", not hasattr(app, "txt_platform_token"))
_legacy_token = app.prefs.get("platform_token")
d3 = app._collect()
check("移除旧设置不改写既有凭据", d3.get("platform_token") == _legacy_token)

# 偏好 → 配置的叠加（只覆盖界面明确管理的字段）
from msgx import prefs as P  # noqa: E402

base = {"napcat": {"hidden": True}, "billing": {"platform_token": "cfg-token"},
        "score": {"keywords": []}, "summary": {}, "watch": {}, "filters": {}}
merged = P.apply_to_config(base, {"napcat_hidden": False, "platform_token": "ui-token"})
check("旧窗口偏好不再覆盖启动配置", merged["napcat"]["hidden"] is True, str(merged["napcat"]))
check("界面 token 覆盖 config", merged["billing"]["platform_token"] == "ui-token",
      merged["billing"]["platform_token"])
merged2 = P.apply_to_config(base, {"platform_token": ""})
check("token 留空 = 沿用 config（不是清空）",
      merged2["billing"]["platform_token"] == "cfg-token", merged2["billing"]["platform_token"])
check("load_raw 不填默认值", P.load_raw(TEST_ROOT / ".ui" / "__not_exist__.yaml") == {},
      str(P.load_raw(TEST_ROOT / ".ui" / "__not_exist__.yaml")))

print("\n=== 协议端隐藏启动器 ===")
vbs = N.vbs_path()
check("VBS 已生成", vbs is not None and vbs.exists(), str(vbs))
if vbs is not None:
    src = vbs.read_text("ascii")  # 必须是纯 ASCII，否则 wscript 会读出错码
    check("VBS 为纯 ASCII", "Run" in src)
    check("VBS 用隐藏窗口样式 0", ", 0, True)" in src, src[-140:].replace("\n", " "))

# 关键安全性质：目录不完整 / 路径写错时必须**拒绝启动**，而不是静默换个目录启动。
tmpd = resources.enter_context(tempfile.TemporaryDirectory(dir=TEST_ROOT))
bad = {"napcat": {"dir": r"Z:\__msgx_nope__", "log_file": os.path.join(tmpd, "n.log")}}
res = N.launch(bad, visible=False)
check("目录不存在时拒绝启动", res.get("ok") is False, str(res))
check("拒绝原因指向配置路径", "__msgx_nope__" in str(res.get("error")), str(res.get("error"))[:120])
check("写下了启动记录（便于排障）", os.path.exists(os.path.join(tmpd, "n.log")))

r = N.preflight(TEST_ROOT, {"napcat": {}})
check("预检能列出缺失文件", isinstance(r["missing"], list) and bool(r["missing"]), str(r["missing"]))
check("文件不齐时 ok = False", r["ok"] is False, str(r))
with patch.object(Path, "exists", return_value=False):
    check("未安装时返回 None", N.resolve_dir({"napcat": {"dir": ""}}) is None)
check("明确配了目录就原样返回（不猜测）",
      N.resolve_dir({"napcat": {"dir": r"Z:\__msgx_nope__"}}) == Path(r"Z:\__msgx_nope__"),
      str(N.resolve_dir({"napcat": {"dir": r"Z:\__msgx_nope__"}})))

# 进程检测用于避免重复启动；日志目录为空不能代表协议端未运行。
print("\n=== 检测「协议端是否已在运行」（v0.5.2）===")
import subprocess as _sp  # noqa: E402

_orig_sp_run = _sp.run
_orig_running = N.running_instances


class _FakeProc:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout
        self.returncode = 0


def _patch_tasklist(stdout: str) -> None:
    _sp.run = lambda *a, **k: _FakeProc(stdout)  # type: ignore[assignment]


# 没有匹配进程时 tasklist 会打印一行「INFO: ...」/「信息: ...」——那不是进程
_patch_tasklist("INFO: No tasks are running which match the specified criteria.\n")
check("没有匹配进程时计数为 0（不把 INFO 行当进程）", N._tasklist_count("QQ.exe") == 0, "")
_patch_tasklist("信息: 没有运行的任务匹配指定标准。\n")
check("中文系统的「信息:」行同样不计数", N._tasklist_count("QQ.exe") == 0, "")
_patch_tasklist('"QQ.exe","11","Console","1","1 K"\n"QQ.exe","22","Console","1","1 K"\n')
check("两行进程就数出 2 个", N._tasklist_count("QQ.exe") == 2, str(N._tasklist_count("QQ.exe")))
_patch_tasklist('"NapCatWinBootMain.exe","9","Console","1","1 K"\n')
_ri = N.running_instances()
check("running_instances 报告注入器数量", _ri["injectors"] == 1, str(_ri))
check("running_instances 的 any 由注入器决定", _ri["any"] is True, str(_ri))
_patch_tasklist("")
_ri0 = N.running_instances()
check("没有实例时 injectors=0 且 any=False", _ri0["injectors"] == 0 and _ri0["any"] is False, str(_ri0))
_sp.run = _orig_sp_run  # type: ignore[assignment]

print("\n=== 日志页：不得把「logs 空着」当成「协议端没启动」的证据 ===")
N.running_instances = lambda: {"injectors": 0, "qq": 0, "any": False}  # type: ignore[assignment]
_empty = resources.enter_context(tempfile.TemporaryDirectory(dir=TEST_ROOT))
os.makedirs(os.path.join(_empty, "logs"), exist_ok=True)
_txt = N.log_tail({"napcat": {"dir": _empty, "log_file": os.path.join(tmpd, "n2.log")}})
check("不再断言「协议端可能从未成功启动过」", "从未成功启动" not in _txt, _txt[-160:])
check("解释「看不到日志 ≠ 没启动」", "不等于" in _txt, _txt[-200:])
check("给出当前进程实况（重复启动一眼可见）", "当前进程" in _txt, _txt[-260:])
check("区分「空目录」这一情形", "空目录" in _txt, _txt[-200:])
_gone = str(TEST_ROOT / "__nope__")
_txt2 = N.log_tail({"napcat": {"dir": _gone, "log_file": os.path.join(tmpd, "n3.log")}})
check("目录不存在时说的是「目录不存在」而不是「空目录」",
      "目录不存在" in _txt2 and "空目录" not in _txt2, _txt2[-200:])
# 注意：dir 留空时 resolve_dir 会去探测常见安装位置，所以这里不一定是「未配置」分支。
# 要保证的只是「给出可读说明」且「不把日志缺失当成没启动的证据」。
with patch.object(N, "resolve_dir", return_value=None):  # 不读取本机已安装 NapCat 的日志。
    _txt3 = N.log_tail({"napcat": {"dir": "", "log_file": os.path.join(tmpd, "n4.log")}})
check("dir 留空时仍给出可读说明且不下否定结论",
      ("未配置" in _txt3 or "logs" in _txt3) and "从未成功启动" not in _txt3, _txt3[-160:])
N.running_instances = _orig_running  # type: ignore[assignment]

import tkinter.messagebox as _mb  # noqa: E402
app.cfg["napcat"] = {"dir": "tests/nonexistent-napcat"}  # 不碰真实协议端的二维码

# 旧连接仍在线时也要等待本轮新码和目标账号的新消息。
print("\n=== 二维码监视：旧连接不能关闭（v0.7.8）===")
app.qr_watching = True
app._apply_health({
    "ok": True, "ws_peers": ["127.0.0.1"], "counters": {}, "stats": {},
})
check("旧连接还在也不许停止扫码监视", app.qr_watching is True, str(app.qr_watching))
app.qr_started_at = time.time() - 600
app._apply_health({
    "ok": True, "ws_peers": ["127.0.0.1"], "counters": {}, "stats": {},
})
check("等待十分钟后旧连接仍不能关闭扫码监视", app.qr_watching is True, str(app.qr_watching))

print("\n=== 二维码监视：每次武装都换代（v0.5.6）===")
app.cfg["napcat"] = {"dir": "tests/nonexistent-napcat"}  # 不碰真实协议端的二维码
_g0 = app.qr_gen
app._start_qrcode_watch(fresh_only=True)
_g1 = app.qr_gen
app._start_qrcode_watch(fresh_only=True)
check("每次调用换代号 +1（重置时的新基线请求不再被旧线程吞掉）",
      app.qr_gen == _g0 + 2, f"{_g0} -> {app.qr_gen}")
check("武装时固定新二维码起点", time.time() - 2 < app.qr_started_at <= time.time(), str(app.qr_started_at))
check("武装后监视为开启态", app.qr_watching is True, str(app.qr_watching))
app.qr_watching = False

print("\n=== 二维码弹窗：展示成功才推进基线（v0.5.6）===")
from PIL import Image as _Img  # noqa: E402

_qrd = resources.enter_context(tempfile.TemporaryDirectory(dir=TEST_ROOT))
_ok_png = os.path.join(_qrd, "ok.png")
_Img.new("RGB", (20, 20), "blue").save(_ok_png)
_ok_mtime = os.stat(_ok_png).st_mtime
app._show_qrcode(_ok_png)
check("成功展示后回填 shown mtime（监视线程据此推进基线）",
      app.qr_shown_mtime == _ok_mtime, f"{app.qr_shown_mtime} vs {_ok_mtime}")
check("弹窗真的建出来了", app.qr_win is not None, str(app.qr_win))
app._close_qrcode()

_bad_png = os.path.join(_qrd, "bad.png")
with open(_bad_png, "wb") as f:
    f.write(b"\x89PNG\r\n\x1a\nnot-a-real-png-body")
app.qr_shown_mtime = 0.0
app._qr_fail_logged = 0.0
_n_before = app.log.get("1.0", "end").count("二维码读取失败")
app._show_qrcode(_bad_png)
check("半张/坏图不回填 shown mtime（下一秒自动重试同一张）",
      app.qr_shown_mtime == 0.0, str(app.qr_shown_mtime))
app._show_qrcode(_bad_png)
app._show_qrcode(_bad_png)
_fail_lines = app.log.get("1.0", "end").count("二维码读取失败") - _n_before
check("坏图时给出可读报错（且只报一次）", _fail_lines == 1, str(_fail_lines))
check("重试期失败日志去重（不每秒刷屏）", _fail_lines == 1, str(_fail_lines))

print("\n=== 事件泵：一个坏事件不得带死全部刷新（v0.5.6）===")
# _drain 靠结尾的 after() 自续；此前任何一个 handler 抛异常都会跳过自续，
# 健康刷新/日志/二维码弹窗从此全部静默失效，界面却看着还活着。
_orig_billing = app._apply_billing
app._apply_billing = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))  # type: ignore[assignment]
app.events.put(("billing", None))          # 会炸的事件
app.events.put(("note", "泵还活着"))        # 排在后面、必须还能被处理的事件
app._drain()                               # 直接跑一轮（不被 after 调度干扰）
app._apply_billing = _orig_billing  # type: ignore[assignment]
check("坏事件被兜住且记了日志", "事件处理异常" in app.log.get("1.0", "end"), "")
check("坏事件之后的事件仍被处理（事件泵未死）", app.status.get() == "泵还活着", app.status.get())

print("\n=== 重启到扫码窗口的完整链路（v0.5.7）===")
with tempfile.TemporaryDirectory(dir=TEST_ROOT) as _tmp:
    _nc = Path(_tmp)
    (_nc / "cache").mkdir()
    (_nc / "launcher.bat").touch()  # 仅用于目录发现，不执行脚本
    _qr = _nc / "cache" / "qrcode.png"
    _Img.new("RGB", (20, 20), "white").save(_qr)
    _old = time.time() - 30
    os.utime(_qr, (_old, _old))
    app.cfg["napcat"] = {"restart_script": "tools/重启协议端.bat"}  # 没有 dir，靠自动发现

    def _fake_restart(cfg):
        # 新码在提权调用返回前写出，监视线程开始时文件已经存在。
        _Img.new("RGB", (20, 20), "green").save(_qr)
        _written = time.time()
        os.utime(_qr, (_written, _written))
        return {"ok": False, "scan": True, "qr_since": _written - 0.01, "note": "测试重置", "log": "测试日志"}

    _before_restart_proc = app.proc
    _receiver = Mock(stdout=None)
    _receiver.poll.return_value = None

    def _fake_start_receiver():
        app.service.proc = _receiver
        return True

    with patch.dict(os.environ, {"NAPCAT_HOME": str(_nc)}), \
            patch.object(N, "restart_target", side_effect=_fake_restart) as _restart, \
            patch.object(_mb, "askyesno", return_value=True), \
            patch.object(app, "start_service", side_effect=_fake_start_receiver), \
            patch.object(app, "_wait_receiver_ready", return_value=True), \
            patch.object(app, "_fetch_health"):
        check("未填目录时 GUI 与启动器定位同一目录", app.napcat_dir() == N.resolve_dir(app.cfg) == _nc)
        app.restart_napcat()
        _deadline = time.monotonic() + 3
        while app.qr_win is None and time.monotonic() < _deadline:
            root.update()
            time.sleep(0.02)
        check("重启只调用一次协议端接口", _restart.call_count == 1)
        check("重启返回前已写好的码经线程和事件泵自动弹出", app.qr_win is not None)
        check("扫码窗口实际可见", app.qr_win is not None and bool(app.qr_win.winfo_viewable()))
        _first_win = app.qr_win
        _deadline = time.monotonic() + 1.2
        while time.monotonic() < _deadline:
            root.update()
            time.sleep(0.02)
        check("同一二维码不会下一秒重建窗口", app.qr_win is _first_win)
        app._close_qrcode()

        # 新一次重置只能等新码，当前缓存虽然很新也不应再次弹出。
        app._start_qrcode_watch(fresh_only=True)
        _deadline = time.monotonic() + 1.2
        while time.monotonic() < _deadline:
            root.update()
            time.sleep(0.02)
        check("新一轮重置忽略上轮缓存二维码", app.qr_win is None)
        app._dispatch_event("qrcode", (app.qr_gen - 1, str(_qr)))
        check("换代后丢弃旧线程已排队事件", app.qr_win is None)

        app.qr_watching = False
        app.qr_gen += 1
        app.qr_shown_mtime = 0.0
        with patch("msgx.gui.tk.Toplevel", side_effect=tk.TclError("测试窗口创建失败")):
            app._show_qrcode(str(_qr))
        check("窗口创建失败不提前确认成功", app.qr_shown_mtime == 0.0 and app.qr_win is None)
        app._show_qrcode(str(_qr))
        check("窗口创建恢复后同一码可重试成功", app.qr_win is not None)
        app._close_qrcode()

        # 图片写入中读取失败后，不再改 mtime，也必须由监视线程重试。
        _qr.write_bytes(b"incomplete PNG")
        _stamp = _qr.stat().st_mtime
        app._start_qrcode_watch()
        _deadline = time.monotonic() + 1.2
        while time.monotonic() < _deadline:
            root.update()
            time.sleep(0.02)
        check("半张图片不会确认展示成功", app.qr_shown_mtime == 0.0)
        _Img.new("RGB", (20, 20), "blue").save(_qr)
        os.utime(_qr, (_stamp, _stamp))
        _deadline = time.monotonic() + 3
        while app.qr_win is None and time.monotonic() < _deadline:
            root.update()
            time.sleep(0.02)
        check("图片完整后相同 mtime 自动重试并弹窗", app.qr_win is not None)
        app.qr_watching = False
        app.qr_gen += 1
        app._close_qrcode()
    app.service.proc = _before_restart_proc

print("\n=== 0.7.8 只有本轮目标账号新消息才能关闭二维码 ===")
app.qr_shown_mtime = 0.0
app._show_qrcode(_ok_png)
app.qr_watching = True
app.qr_started_at = time.time() - 2
app._login_verify_since = app.qr_started_at
app._login_account = "123"
app._login_pending = True
app._login_busy = False
app._apply_health({"ws_peers": ["127.0.0.1"], "ws_connected_at": app.qr_started_at - 10})
check("保护期内旧连接不关闭二维码", app.qr_win is not None and app.qr_watching)
_qr_health = {"ws_peers": ["127.0.0.1"], "ws_connected_at": app.qr_started_at + 1,
              "protocol": {"state": "connected"}}
app._apply_health(_qr_health)
check("新连接和在线心跳也不能代替新消息关码", app.qr_win is not None and app.qr_watching)
_qr_health["last_protocol_message"] = dict(received_at=time.time(), message_time=int(time.time()), self_id="456")
app._apply_health(_qr_health)
check("其他账号的新消息不能关闭目标账号二维码", app.qr_win is not None and app.qr_watching and app._login_pending)
_qr_health["last_protocol_message"]["self_id"] = "123"
app._login_busy = True
app._apply_health(_qr_health)
check("重启尚未结束时旧进程新消息不能判定成功", app.qr_win is not None and app.qr_watching and app._login_pending)
app._login_busy = False
app._apply_health(_qr_health)
check("收到目标账号本轮新消息才关闭二维码并确认成功", app.qr_win is None and not app.qr_watching
      and not app._login_pending and "登录成功" in app.status.get())
app._close_qrcode()
check("图片列明确显示已过滤", App._media_label({"media_state": "filtered"}) == "已过滤")
check("普通无图消息仍显示横线", App._media_label({"media_state": "none", "text": "普通文字"}) == "—")

_trace = (TEST_ROOT / "data" / "logs" / "gui.log").read_text(encoding="utf-8")
check("持久日志包含版本与进程", "启动 version=" in _trace and f"pid={os.getpid()}" in _trace)
check("持久日志能定位检测与展示环节", "检测到二维码" in _trace and "已弹出扫码窗口" in _trace)

print("\n=== 生成进度、完整摘要与消费明细（v0.6.0）===")
check("消费明细紧邻设置，全文有独立页", [app.nb.tab(t, "text") for t in app.nb.tabs()] ==
      ["运行状态", "实时消息", "设置", "消费明细", "摘要全文"])
_saved_proc = app.proc
app.service.proc = object()  # 仅模拟已启动；拦截线程，禁止真实请求。
_saved_prefs = dict(app.prefs)
_saved_prompt = app.txt_summary_prompt.get("1.0", "end").strip()
_saved_chars = app.v_summary_chars.get()
app.txt_summary_prompt.delete("1.0", "end")
app.txt_summary_prompt.insert("1.0", "请按主题总结到 {{目标字数}} 字")
app.v_summary_chars.set("4200")
app.prefs["unrelated_test_preference"] = "保持原样"
with patch("msgx.gui.prefs_mod.save") as _save:
    check("保存提示词与字数且下一次生成生效", app.save_prefs()
          and _save.call_args.args[0]["summary_target_chars"] == 4200
          and _save.call_args.args[0]["summary_prompt"] == "请按主题总结到 {{目标字数}} 字"
          and all(text in app.v_summary_schedule_desc.get() for text in ("4200", "8400", "12600")))
    check("保存保留不归此页管理的偏好", _save.call_args.args[0]["unrelated_test_preference"] == "保持原样")
app.txt_summary_prompt.delete("1.0", "end")
app.txt_summary_prompt.insert("1.0", "尚未保存的内容")
app.v_summary_chars.set("9000")
_full_text = "# 本期讨论总览\n\n**工具进展**\n\n" + "完整保留的内容。" * 400 + "\n\n**后续事项**\n\n全文最后一句。"
_report_path = str((TEST_ROOT / "gui-test-full.html").resolve())
Path(_report_path).write_text("<html>本地假摘要</html>", encoding="utf-8")
app._show_report({"path": _report_path, "content": _full_text, "chars": len(_full_text)})
check("本地阅读完整展示全文及末尾内容", "全文最后一句。" in app.report_text.get("1.0", "end")
      and len(app.report_text.get("1.0", "end")) > 3000)
check("总标题和主题小标题使用加粗样式", bool(app.report_text.tag_ranges("title")) and bool(app.report_text.tag_ranges("heading")))
check("完整文件路径显示在页面且可打开", app.v_report_path.get() == _report_path and app.btn_open_report.instate(["!disabled"]))
with patch("threading.Thread"):
    app._render_usage({"recorded_cost_cny": 0.001, "historical_unattributed_cny": 0.25,
        "groups": [{"purpose": "图片理解", "source_type": "纯图片", "calls": 2,
                    "in_tokens": 100, "out_tokens": 20, "cost_cny": 0.001, "unknown_calls": 1}],
        "items": [{"id": 7, "ts": time.time(), "purpose": "图片理解", "source_type": "纯图片",
                   "source_label": "消息 #11", "model": "test-model", "in_tokens": None, "out_tokens": None,
                   "cache_hit_tokens": None, "cost_cny": None, "status": "失败，用量未知"}]})
    check("未知费用不显示为零", app.usage_table.item("7", "values")[3:7] == ("未知", "未知", "未知", "未知"))
    check("按用途和消息类型汇总且明确估算与今日费用", "纯图片" in app.usage_groups.item(app.usage_groups.get_children()[0], "values")
          and "估算" in app.v_usage.get() and "今日消费" in app.v_usage.get())
    app.usage_table.selection_set("7")
    app._usage_selected()
    app._dispatch_event("usage_sources", ("7", "消息原文已经读取"))
    check("来源加载完成后移除等待提示", "消息原文已经读取" in app.usage_detail.get("1.0", "end")
          and "正在读取" not in app.usage_detail.get("1.0", "end"))
    app._dispatch_event("usage_sources", ("8", "旧选择的过期响应"))
    check("切换记录后不混入过期来源响应", "过期响应" not in app.usage_detail.get("1.0", "end"))
    app.usage_table.selection_remove("7")
app.service.proc = _saved_proc

app.reset_summary_prompt()
from msgx.summarize import DEFAULT_DIGEST_PROMPT  # noqa: E402
check("恢复默认仅修改编辑框，尚需保存", app.txt_summary_prompt.get("1.0", "end").strip() == DEFAULT_DIGEST_PROMPT.strip()
      and app._summary_options()["prompt"] == "请按主题总结到 {{目标字数}} 字"
      and app.v_summary_chars.get() == "9000")
app.prefs = _saved_prefs
app.txt_summary_prompt.delete("1.0", "end")
app.txt_summary_prompt.insert("1.0", _saved_prompt)
app.v_summary_chars.set(_saved_chars)

print("\n=== 状态和错误仅在界面内显示，不弹通知 ===")
_labels = [str(w.cget("text")) for w in allw if isinstance(w, (ttk.Label, ttk.LabelFrame, ttk.Checkbutton))]
check("删除热点关键词和摘要频率设置", "热点关注词" not in _labels and "摘要频率" not in _labels)
check("图片规则明确本地初筛与启用后自动 API 的边界", any("表情包直接过滤" in value for value in _labels)
      and any("高分图片成功解析才纳入摘要" in value for value in _labels)
      and "纯图片（消息未附带文字）" in _labels)
with patch.object(_mb, "showinfo") as _info, patch.object(_mb, "showerror") as _error:
    app.refresh_billing()
    check("未启动时刷新账单仅显示状态栏", "先启动服务" in app.status.get())
    app.prune_groups()
    check("未启动时查询群仅显示状态栏", "先启动服务" in app.status.get())

    _chars = app.v_summary_chars.get()
    app.v_summary_chars.set("不是整数")
    check("无效设置直接指出问题", not app.save_prefs() and "摘要目标字数必须是" in app.status.get())
    app.v_summary_chars.set(_chars)
    with patch("msgx.gui.prefs_mod.save", side_effect=OSError("测试保存失败")):
        check("保存失败留在状态栏和日志", not app.save_prefs() and "测试保存失败" in app.status.get()
              and "测试保存失败" in app.log.get("1.0", "end"))

    with patch.object(app, "save_prefs", return_value=True), patch.object(Path, "unlink"), \
            patch("msgx.service_process.subprocess.Popen", side_effect=OSError("测试服务启动失败")):
        app.start_service()
    check("服务启动失败留在状态栏和日志", app.proc is None and "测试服务启动失败" in app.status.get()
          and "测试服务启动失败" in app.log.get("1.0", "end"))
    app.service.proc = object()
    with patch.object(Path, "touch", side_effect=OSError("测试服务停止失败")):
        app.stop_service()
    check("服务停止失败留在状态栏和日志", "测试服务停止失败" in app.status.get()
          and "测试服务停止失败" in app.log.get("1.0", "end"))
    app.service.proc = _saved_proc

    app._login_finished({"ok": False, "note": "测试协议端启动失败"})
    check("协议端失败留在状态栏和日志", "测试协议端启动失败" in app.status.get()
          and "测试协议端启动失败" in app.log.get("1.0", "end"))
    app._dispatch_event("exit", 1)
    check("服务异常退出留在状态栏", "服务异常退出" in app.status.get())
    check("以上操作均不弹通知框", not _info.called and not _error.called)

print("\n=== 0.6.2 登录失效与恢复入口 ===")
app._apply_health({"ws_peers": ["127.0.0.1"], "protocol": {
    "state": "login_required", "since": time.time() - 30,
    "message": "QQ 登录已失效，需要重新扫码"}})
check("登录失效不能因 WS 仍存在就显示在线", "登录失效" in app.v_peer.get())
check("运行状态给出明确恢复入口", bool(app.btn_relogin.grid_info()) and "重新扫码" in app.v_protocol_detail.get())
with patch.object(N, "refresh_login_qrcode", return_value={"ok": False, "scan": True,
        "qr_since": time.time(), "note": "已刷新二维码"}) as _refresh, \
        patch("threading.Thread") as _thread, patch.object(app.events, "put") as _put, \
        patch.object(app, "_start_qrcode_watch") as _watch, patch.object(app, "restart_napcat") as _restart:
    app._login_busy = False
    app.relogin_napcat()
    _thread.call_args.kwargs["target"]()
    app._dispatch_event(*_put.call_args.args[0])
    check("过期二维码只请求新码，不强制重启任何 QQ", _refresh.call_count == 1
          and _watch.called and not _restart.called and not app._login_busy)
app._apply_health({"ws_peers": ["127.0.0.1"], "protocol": {"state": "offline", "message": "QQ 心跳报告离线"}})
check("心跳离线不会显示健康", "QQ 已离线" in app.v_peer.get())
for _state, _label in (("stalled", "疑似停止接收"), ("recovering", "正在恢复")):
    app._apply_health({"ws_peers": ["127.0.0.1"], "protocol": {
        "state": _state, "message": "测试：当前账号长时间未收到消息"}})
    check("静默停收和恢复等待不被 WS 存活覆盖", _label in app.v_peer.get()
          and "长时间未收到" in app.v_protocol_detail.get())
app._apply_health({"protocol": {"state": "disconnected", "message": "等待 NapCat 自动重连"}})
check("普通断线不诱导重复启动", "自动重连" in app.v_peer.get() and not app.btn_relogin.grid_info())
app._apply_health({"ws_peers": ["127.0.0.1"], "protocol": {"state": "connected"}})
check("重连后清除登录故障说明", "已连接" in app.v_peer.get() and not app.v_protocol_detail.get())

print("\n=== 0.7.6 移除自动登录、保留手动恢复与消费排序 ===")
check("删除无用自动登录控件与方法", not hasattr(app, "btn_login") and not hasattr(app, "auto_login"))
check("启停与强制重启均在服务状态栏", app.btn_start.master.master.cget("text") == "服务状态"
      and app.btn_stop.master == app.btn_start.master and app.btn_restart.master == app.btn_start.master)
check("刷新账单在服务状态栏余额旁", app.btn_billing.master.master.cget("text") == "服务状态")
app._apply_billing({"source": "estimate", "balance": {"ok": False, "error": "未查询官方余额"}})
check("无法查询的余额明确引导官方平台", app.v_balance.get() == "请到官方平台查看")
with patch.dict(app.prefs, {"api": {"base_url": "https://api.openai.com/v1"}}), \
        patch("msgx.gui.open_url") as _open_platform:
    app._open_billing_platform()
    check("OpenAI 平台入口不携带凭据", _open_platform.call_args.args == (
        "https://platform.openai.com/settings/organization/billing/overview",))
with patch.dict(app.prefs, {"api": {"base_url": "https://custom.invalid/v1"}}), \
        patch("msgx.gui.open_url") as _open_platform:
    app._open_billing_platform()
    check("自定义接口不误开其他平台", not _open_platform.called and "自定义接口" in app.status.get())
_before_billing_proc = app.proc
app.service.proc = object()
with patch("threading.Thread") as _thread, patch("msgx.local_client.urllib.request.build_opener") as _opener, \
        patch.object(app.events, "put") as _put, patch.object(app, "refresh_usage") as _usage:
    _opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps({
        "ok": True, "source": "estimate", "today_cny": 0.15, "total_cny": 0.3}).encode()
    app.refresh_billing()
    app.refresh_billing()
    check("账单刷新立即显示忙碌且防重复", _thread.call_count == 1 and app._billing_busy
          and app.btn_billing.instate(["disabled"]) and "正在刷新" in app.v_billing_feedback.get()
          and "开始刷新账单" in app.log.get("1.0", "end"))
    _thread.call_args.kwargs["target"]()
    app._dispatch_event(*_put.call_args.args[0])
    check("账单成功更新明细并恢复按钮", not app._billing_busy and app.btn_billing.instate(["!disabled"])
          and _usage.called and "已刷新" in app.v_billing_feedback.get()
          and "本地" in app.v_billing_feedback.get() and "0.30" in app.v_total.get())
    _billing_feedback = app.v_billing_feedback.get()
    app._apply_health({"billing": {"source": "estimate", "total_cny": 0.3}})
    check("健康刷新不清除账单结果反馈", app.v_billing_feedback.get() == _billing_feedback)
    _opener.return_value.open.side_effect = RuntimeError("sk-test-private-token-12345678")
    app.refresh_billing()
    _thread.call_args.kwargs["target"]()
    app._dispatch_event(*_put.call_args.args[0])
    check("账单失败恢复按钮且不暴露异常原文", not app._billing_busy and app.btn_billing.instate(["!disabled"])
          and "刷新失败" in app.v_billing_feedback.get() and "RuntimeError" in app.v_billing_feedback.get()
          and "private-token" not in app.v_billing_feedback.get())
    app._billing_busy = True
    app._billing_finished({"ok": False, "error": "Bearer secret-auth-token"})
    check("账单服务错误也脱敏", "secret-auth-token" not in app.v_billing_feedback.get()
          and "已隐藏密钥" in app.v_billing_feedback.get())
app.service.proc = _before_billing_proc
_before_restart_proc = app.proc
app.service.proc = None
_receiver = Mock(stdout=None)
_receiver.poll.return_value = None
_restart_steps = []


def _start_test_receiver():
    _restart_steps.append("start")
    app.service.proc = _receiver
    return True


def _ready_test_receiver(*args, **kwargs):
    _restart_steps.append("ready")
    return True


def _restart_test_target(cfg):
    _restart_steps.append("restart")
    return {"ok": False, "scan": True, "qr_since": time.time(), "account": "123", "note": "请扫码"}


with patch("threading.Thread") as _thread, patch.object(_mb, "askyesno", return_value=True), \
        patch.object(N, "restart_target", side_effect=_restart_test_target) as _restart, \
        patch.object(app, "start_service", side_effect=_start_test_receiver) as _start, \
        patch.object(app, "_wait_receiver_ready", side_effect=_ready_test_receiver) as _ready, \
        patch.object(app.events, "put") as _put, patch.object(app, "_start_qrcode_watch") as _watch:
    app.restart_napcat()
    app.restart_napcat()
    check("强制重启保留且防重复", _thread.call_count == 1 and app._login_busy)
    _thread.call_args.kwargs["target"]()
    app._dispatch_event(*_put.call_args.args[0])
    check("服务未启动时先启动且确认就绪才重启协议端", _restart_steps == ["start", "ready", "restart"]
          and _start.call_count == 1 and _ready.call_count == 1)
    check("强制扫码回调进入新消息待验证而非登录成功", _restart.call_count == 1 and not app._login_busy
          and _watch.called and app._login_pending)

print("\n=== 0.7.8 接收服务失败门禁和进程归属 ===")
app.service.proc = None
with patch.object(_mb, "askyesno", return_value=True), \
        patch.object(app, "start_service", return_value=False), \
        patch.object(N, "restart_target") as _restart, \
        patch("threading.Thread") as _thread:
    app.restart_napcat()
    check("接收服务启动失败不进入协议重启线程", not _restart.called and not _thread.called
          and not app._login_busy and app.btn_restart.instate(["!disabled"]))

app.service.proc = _receiver
with patch.object(_mb, "askyesno", return_value=True), \
        patch.object(app, "start_service") as _start, \
        patch.object(app, "_wait_receiver_ready", return_value=False), \
        patch.object(app, "_stop_unresponsive_receiver", side_effect=OSError("测试旧进程无法退出")), \
        patch.object(N, "restart_target") as _restart, \
        patch("threading.Thread") as _thread, patch.object(app.events, "put") as _put:
    app.restart_napcat()
    _thread.call_args.kwargs["target"]()
    app._dispatch_event(*_put.call_args.args[0])
    check("接收服务未就绪不会重启协议端且恢复按钮", not _restart.called and not _start.called
          and not app._login_busy and not app._login_pending and app.btn_restart.instate(["!disabled"]))

_ready_cfg = {**app.cfg, "napcat": {"account": "123"}}
for _health_result, _socket_error, _expected in [
        ({"ok": True, "target_account": "123"}, None, True),
        ({"ok": True, "target_account": "456"}, None, False),
        ({"ok": False, "target_account": "123"}, None, False),
        ({"ok": True, "target_account": "123"}, OSError("测试 WS 端口未监听"), False)]:
    with patch("msgx.local_client.urllib.request.build_opener") as _opener, \
            patch("msgx.ui.login.socket.create_connection", side_effect=_socket_error) as _socket, \
            patch("msgx.gui.time.monotonic", side_effect=[0, 0, 1]), \
            patch("msgx.gui.time.sleep"), patch.object(Path, "exists", return_value=False):
        _opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(_health_result).encode()
        _ready_result = app._wait_receiver_ready(_receiver, _ready_cfg, timeout=1)
        check("就绪门禁同时核对健康结果、目标账号和 WS 端口", _ready_result is _expected,
              f"health={_health_result}, socket_error={bool(_socket_error)}, ready={_ready_result}")
        check("健康检查仅请求本机端点", _opener.return_value.open.call_args.args[0].full_url
              == f"http://127.0.0.1:{app.cfg['onebot']['http_port']}/health")
        if _socket.called:
            check("WS 就绪检查使用已配置本机端口", _socket.call_args.args[0] == ("127.0.0.1", app.cfg["onebot"]["ws_port"]))

for _case in ("进程退出", "关闭界面", "停止信号", "就绪超时"):
    _receiver.poll.return_value = 1 if _case == "进程退出" else None
    app.closing = _case == "关闭界面"
    with patch("msgx.local_client.urllib.request.build_opener") as _opener, \
            patch("msgx.ui.login.socket.create_connection") as _socket, \
            patch.object(Path, "exists", return_value=_case == "停止信号"):
        _ready_result = app._wait_receiver_ready(_receiver, _ready_cfg, timeout=0 if _case == "就绪超时" else 1)
        check(f"就绪等待遇到{_case}立即返回失败", not _ready_result and not _opener.return_value.open.called and not _socket.called)
app.closing = False
_receiver.poll.return_value = None

_old_receiver = Mock(stdout=Mock())
app.service.proc = _receiver
app.v_service.set("新进程启动中")
app._dispatch_event("health", (_old_receiver, {"ok": True}))
check("旧进程健康响应不把新服务提前标成运行中", app.v_service.get() == "新进程启动中")
app._dispatch_event("exit", (_old_receiver, 1))
check("旧进程延迟退出事件不清除新接收进程", app.proc is _receiver)
app._dispatch_event("exit", (_receiver, 2))
check("当前接收进程退出才恢复启动按钮", app.proc is None and app.btn_start.instate(["!disabled"])
      and "服务异常退出" in app.status.get())
app._dispatch_event("health", (_receiver, {"ok": True}))
check("退出后的排队健康响应不会把服务改回运行中", app.v_service.get() == "未运行")
app.service.proc = _before_restart_proc

with patch("threading.Thread") as _thread, \
        patch.object(N, "refresh_login_qrcode", return_value={"ok": False, "scan": True, "note": "请重新扫码"}) as _refresh, \
        patch.object(app, "_start_qrcode_watch") as _watch:
    app.relogin_napcat()
    app.relogin_napcat()
    check("重新扫码防止重复点击", _thread.call_count == 1 and app.btn_relogin.instate(["disabled"]))
    _thread.call_args.kwargs["target"]()
    app._login_finished({"ok": False, "scan": True, "note": "请重新扫码"})
    check("移除自动登录后扫码仍可完成并恢复控件", _refresh.call_count == 1 and _watch.called
          and not app._login_busy and app.btn_relogin.instate(["!disabled"]))

print("\n=== 0.6.5 新消息验证 ===")
app._login_verify_since = time.time() - 2
app._login_finished({"ok": True, "account": "123", "note": "QQ 已在线，等待新消息验证"})
check("QQ 在线不能直接宣告成功", app._login_pending and "等待新消息" in app.status.get())
_health = {"protocol": {"state": "connected"}, "ws_peers": ["127.0.0.1"],
           "ws_connected_at": app._login_verify_since - 1, "counters": {"received": 9999}}
app._apply_health(_health)
check("连接与接收总计都不能代替真实新消息证据", app._login_pending and "等待新消息" in app.v_peer.get())
for _receipt, _stamp, _account in [(app._login_verify_since-1, time.time(), "123"),
                                   (time.time(), app._login_verify_since-100, "123"),
                                   (time.time(), time.time(), "456")]:
    _health["last_protocol_message"] = dict(received_at=_receipt, message_time=_stamp, self_id=_account)
    app._apply_health(_health)
    check("旧接收、历史消息或其他账号不算此次登录成功", app._login_pending and "等待新消息" in app.v_peer.get())
app._login_verify_since = time.time() - 65
app._login_wait_noted = False
app._apply_health({"protocol": {"state": "connected"}})
check("超时只标记未验证，不谎报失败", app._login_pending and "尚未验证" in app.status.get() and "失败" not in app.status.get())
_health["last_protocol_message"] = dict(received_at=time.time(), message_time=int(time.time()), self_id="123")
app._apply_health(_health)
check("真实新消息到达才成功", not app._login_pending and "登录成功" in app.status.get()
      and "已验证消息接收" in app.v_peer.get())

_usage_data = {"groups": [], "items": []}
for _i, (_purpose, _cost, _tokens, _calls) in enumerate([
        ("摘要总结", 2.0, 9, 12), ("图片理解", 10.0, 100, 2), ("摘要总结", 0.5, 11, 100)]):
    _usage_data["groups"].append(dict(purpose=_purpose, source_type="文字", calls=_calls,
        in_tokens=_tokens, out_tokens=_tokens * 2, cost_cny=_cost, unknown_calls=1, today_cost_cny=_cost / 2))
    _usage_data["items"].append(dict(id=_i, ts=time.time(), purpose=_purpose, source_type="文字", source_label="测试",
        model="test", in_tokens=_tokens, out_tokens=_tokens * 2, cache_hit_tokens=0, cost_cny=_cost, status="完成", today_cost_cny=_cost / 2))
_usage_data["items"].append(dict(_usage_data["items"][0], id=3, cost_cny=None, in_tokens=None, today_cost_cny=None))
_usage_data["items"].append(dict(_usage_data["items"][0], id=4, purpose="消息评分"))
_usage_data["groups"].append(dict(_usage_data["groups"][0], purpose="纪要分块"))
app._render_usage(_usage_data)
check("隐藏旧用途且今日消费替换用途状态", not app.usage_table.exists("4") and len(app.usage_groups.get_children()) == 3
      and "retired" not in app.usage_table["columns"] and "今日消费" in app.usage_table.heading("today", "text")
      and "总金额" in app.usage_groups.heading("cost", "text"))
for _key, _expected in [("cost", [100, 9, 11]), ("calls", [11, 9, 100]),
                         ("input", [100, 11, 9]), ("output", [100, 11, 9]), ("today", [100, 9, 11])]:
    app._sort_usage(app.usage_groups, _key)
    check(f"汇总 {_key} 按数值降序", [int(app.usage_groups.set(i, "input")) for i in app.usage_groups.get_children()] == _expected)
app._sort_usage(app.usage_table, "cost")
check("明细金额数值降序且未知在末尾", app.usage_table.get_children() == ("1", "0", "2", "3"))
app._sort_usage(app.usage_table, "cost")
check("再次点击升序且未知仍在末尾", app.usage_table.get_children() == ("2", "0", "1", "3"))
app._render_usage(_usage_data)
check("刷新后保留排序方向", app.usage_table.get_children() == ("2", "0", "1", "3")
      and app.usage_table.heading("cost", "text").endswith("▲"))
_usage_usd = {"groups": [{**_usage_data["groups"][0], "cost_usd": 0.02}],
              "items": [{**_usage_data["items"][0], "cost_usd": 0.02, "service_tier": "default", "cache_write_tokens": 22},
                        {**_usage_data["items"][1]}],
              "openai_utc_days": [{"day": "2026-09-25", "cost_usd": 0.0449043, "calls": 3,
                                    "unknown_calls": 1, "unknown_usd_calls": 1}]}
app._render_usage(_usage_usd)
check("美元与服务层级显示，历史不伪造美元", app.usage_table.set("0", "usd") == "0.020000"
      and app.usage_table.set("0", "tier") == "default" and app.usage_table.set("1", "usd") == "未知")
check("缓存写入显示且历史缺失保持未知", app.usage_table.set("0", "cache_write") == "22"
      and app.usage_table.set("1", "cache_write") == "未知" and "缓存读" in app.usage_table.heading("cache", "text"))
check("北京与平台UTC日期明确区分", "北京" in app.usage_table.heading("time", "text")
      and "UTC 00:00 = 北京 08:00" in app.v_openai_utc.get() and "2026-09-25：$0.044904" in app.v_openai_utc.get()
      and "1 次未知" in app.v_openai_utc.get() and "本地估算" in app.v_openai_utc.get())

print("\n=== 0.7.0 API 配置与密钥隔离 ===")
from msgx import api_settings
_fake_key = "sk-msgx-GUI-TEST-NOT-A-REAL-KEY"
for _key, _value in api_settings.DEFAULTS.items():
    app.v_api[_key].set(str(_value))
app.v_summary_chars.set("3000")
app.v_api["provider"].set("自定义服务")
app.v_api["model"].set("future-model")
app.v_api_key.set(_fake_key)
with patch("msgx.ui.settings.credentials.save") as _save_key, \
        patch("msgx.ui.settings.credentials.read", return_value=_fake_key), \
        patch("msgx.gui.prefs_mod.save") as _save_prefs:
    check("保存自定义 API 设置", app.save_prefs())
    _saved = _save_prefs.call_args.args[0]
    check("保存参数不暗中保存输入密钥", not _save_key.called and app.v_api_key.get() == _fake_key)
    check("独立保存密钥", app.save_api_key())
    check("密钥仅交给系统凭据存储", _save_key.call_args.args == ("https://api.openai.com/v1", _fake_key)
          and _fake_key not in json.dumps(_saved) and not app.v_api_key.get())
    check("平台和模型可编辑且界面只显示配置状态", _saved["api"]["model"] == "future-model"
          and _saved["api"]["provider"] == "自定义服务" and "已配置" in app.v_api_key_status.get()
          and _fake_key not in app.v_api_key_status.get())
app.v_api["base_url"].set("https://other.invalid/v1")
with patch("msgx.ui.settings.credentials.read", return_value="") as _read_key, \
        patch("msgx.ui.settings.credentials.save") as _save_key, patch("msgx.gui.prefs_mod.save"):
    app._api_key_status()
    check("切换地址不携带旧密钥", "未配置" in app.v_api_key_status.get() and app.save_prefs()
          and not _save_key.called and _read_key.call_args.args == ("https://other.invalid/v1",))
app.v_api_key.set(_fake_key)
with patch("msgx.ui.settings.filedialog.asksaveasfilename", return_value="fake-api.yaml"), \
        patch("msgx.ui.settings.credentials.read", return_value=_fake_key), \
        patch("msgx.gui.Path.write_text") as _write:
    app.export_api_config()
    _export = yaml_config.loads(_write.call_args.args[0])
    check("导出公开参数与凭据引用，不含明文密钥", set(_export) == set(api_settings.DEFAULTS) | {"profile_id", "credential_ref"}
          and _fake_key not in _write.call_args.args[0])
with patch("msgx.ui.settings.filedialog.askopenfilename", return_value="fake-api.yaml"), \
        patch("msgx.gui.Path.read_text", return_value=yaml_config.dumps(api_settings.DEFAULTS)):
    app.import_api_config()
    check("导入默认配置并清空待保存密钥", app.v_api["model"].get() == "gpt-6-luna"
          and app.v_api["base_url"].get() == "https://api.openai.com/v1" and not app.v_api_key.get())
with patch("msgx.ui.settings.filedialog.askopenfilename", return_value="fake-api.yaml"), \
        patch("msgx.gui.Path.read_text", return_value=yaml_config.dumps({"api_key": _fake_key})):
    app.import_api_config()
    check("拒绝含密钥配置文件且错误不回显密钥", "导入失败" in app.status.get() and _fake_key not in app.status.get())
with patch("msgx.ui.settings.credentials.delete") as _delete:
    app.delete_api_key()
    check("待保存导入草稿不会误删当前档案密钥", not _delete.called)
    check("旧文件创建独立待保存档案", app._api_import["legacy"] and app.save_api_profile()
          and app._api_selected.startswith("import_"))
    app.delete_api_key()
    check("明确删除仅作用于导入档案", _delete.call_args.args == ("https://api.openai.com/v1",)
          and _delete.call_args.kwargs["profile_id"] == app._api_selected)
app.v_api["base_url"].set("http://other.invalid/v1")
with patch("msgx.ui.settings.credentials.save") as _save_key, patch("msgx.gui.prefs_mod.save") as _save_prefs:
    check("无效地址禁止保存", not app.save_prefs() and not _save_key.called and not _save_prefs.called)

print("\n=== 多 API 配置选择与独立保存 ===")
app._show_api_profile("openai")
app.v_api["base_url"].set("https://api.openai.com/v1")
app.v_api["model"].set("my-openai-model")
app.v_api["service_tier"].set("flex")
app.v_api_key.set(_fake_key)
with patch("msgx.gui.prefs_mod.save") as _save_prefs, patch("msgx.ui.settings.credentials.save") as _save_key:
    check("API参数独立保存", app.save_api_profile())
    app.api_selector.current(list(app._api_profiles).index("deepseek"))
    app._select_api_profile()
    check("下拉选择即切换并保存 DeepSeek", app._api_selected == "deepseek"
          and _save_prefs.call_args.args[0]["active_api_profile"] == "deepseek"
          and app.v_api["model"].get() == app._api_profiles["deepseek"]["model"])
    check("切换不自动保存密钥且不同配置不带入密钥草稿", not _save_key.called
          and not app.v_api_key.get())
    app.v_api["model"].set("my-deepseek-model")
    check("DeepSeek参数独立保存", app.save_api_profile())
    app.api_selector.current(list(app._api_profiles).index("openai"))
    app._select_api_profile()
    check("切回 OpenAI 保留两套独立模型", app.v_api["model"].get() == "my-openai-model"
          and app._api_profiles["deepseek"]["model"] == "my-deepseek-model")
    check("服务档位随配置独立保存", app.v_api["service_tier"].get() == "flex"
          and app._api_profiles["deepseek"]["service_tier"] == "default"
          and _save_prefs.call_args.args[0]["api_profiles"]["openai"]["service_tier"] == "flex")
    check("切回原配置恢复密钥草稿并可单独保存", app.v_api_key.get() == _fake_key and app.save_api_key()
          and _save_key.call_args.kwargs == {"profile_id": "openai"} and not app.v_api_key.get())
    _public = _save_prefs.call_args.args[0]
    check("多配置保存不含密钥", _fake_key not in json.dumps(_public)
          and {"openai", "deepseek"}.issubset(_public["api_profiles"]))
    with patch("msgx.gui.prefs_mod.load", return_value=_public):
        app.reload_prefs()
        check("重新加载保留选择与配置", app._api_selected == "openai"
              and app.v_api["model"].get() == "my-openai-model")
    _previous_profiles = dict(app._api_profiles)
    app.add_api_profile()
    check("可新增自定义且不覆盖内置配置", app._api_selected == "custom_1"
          and {k:v for k,v in app._api_profiles.items() if k != "custom_1"} == _previous_profiles
          and not app.v_api_key.get())
    app.v_api["provider"].set("自定义测试平台")
    app.v_api_key.set(_fake_key)
    app.save_api_profile()
    app.save_api_key()
    check("同地址的自定义配置密钥也独立", _save_key.call_args.kwargs == {"profile_id": "custom_1"})
with patch("msgx.ui.settings.credentials.delete") as _delete:
    app.delete_api_key()
    check("删除只作用于所选配置", _delete.call_args.kwargs == {"profile_id": "custom_1"})
app._apply_health({"llm_available": True, "vision_enabled": True, "api_provider": "DeepSeek", "api_model": "test-model"})
check("运行状态展示服务实际使用的平台模型", "DeepSeek / test-model" in app.v_llm.get())

print("\n=== 本地历史摘要与主题阅读（v0.7.7）===")
_history_db = Path(app.cfg["app"]["db_path"])
_first_text = "# 假日报标题\n\n## 第一主题\n\n" + "第一主题完整内容。" * 80 + "\n\n**第二主题**\n\n第二主题最后一句。"
_older_text = "旧版完整段落，没有 Markdown 标题。\n第二段内容保留。"
with closing(sqlite3.connect(_history_db)) as _conn:
    _conn.execute("CREATE TABLE summaries(id INTEGER PRIMARY KEY,window_start INTEGER,window_end INTEGER,"
                  "kind TEXT,content TEXT,report_path TEXT,msg_count INTEGER,created_at INTEGER)")
    _conn.executemany("INSERT INTO summaries VALUES(?,?,?,?,?,?,?,?)", [
        (1, 1790179200, 1790265600, "daily", _older_text, "", 50, 100),
        (2, 1790265600, 1790352000, "daily", _first_text, str(TEST_ROOT / "missing.html"), 120, 200),
        (3, 1790179200, 1790265600, "periodic", "旧版摘要只隐藏", "", 50, 300),
    ])
    _conn.commit()
_before_db = _history_db.read_bytes()
# 清空先前假生成状态，仅在本地 fixture 验证启动默认最新。
app._report_content = ""
app._report_identity = None
app._summary_path = ""
app.report_history.selection_remove(*app.report_history.selection())
app._report_history_busy = False
with patch("threading.Thread") as _thread, patch("msgx.local_client.urllib.request.build_opener") as _network:
    with patch("msgx.ui.settings.sqlite3.connect", wraps=sqlite3.connect) as _connect:
        app.refresh_report_history()
        _thread.call_args.kwargs["target"]()
        _read_call = _connect.call_args
        while not app.events.empty():
            _kind, _value = app.events.get_nowait()
            if _kind == "report_history":
                app._dispatch_event(_kind, _value)
    check("摘要数据库连接明确只读", "?mode=ro" in _read_call.args[0] and _read_call.kwargs["uri"])
    check("启动默认内容日期最新的摘要", app.report_history.selection() == ("2",)
          and "假日报标题" in app.report_text.get("1.0", "end"))
    check("旧版类型不显示且不影响最新日报选择", not app.report_history.exists("3"))
    check("历史列表显示标题、完整日期、类型和字数", "假日报标题" in app.report_history.item("2", "text")
          and "2026-09-25 00:00 — 2026-09-26 00:00" in app.report_history.item("detail-2", "text")
          and "日报" in app.report_history.item("detail-2", "text") and "字" in app.report_history.item("detail-2", "text"))
    check("HTML缺失时数据库正文可读", "第二主题最后一句。" in app.report_text.get("1.0", "end")
          and app.btn_open_report.instate(["disabled"]))
    check("标题识别成目录及淡色主题块", list(app.report_outline.get(0, "end")) == ["第一主题", "第二主题"]
          and bool(app.report_text.tag_ranges("card0")) and bool(app.report_text.tag_ranges("card1")))
    check("目录有纵向滚动且类型字数优先显示", bool(app.report_outline.cget("yscrollcommand"))
          and app.report_history.item("detail-2", "text").startswith("日报 · "))
    root.update_idletasks()
    app.report_outline.selection_set(1)
    app._report_jump()
    check("主题目录可定位对应正文", app.report_text.yview()[0] > 0 and len(app._report_outline) == 2)
    _scroll = app.report_text.yview()
    app._render_report_history(app._report_history_seq, list(app._report_items.values()), "")
    check("自动刷新同一摘要保持阅读位置及目录选择", app.report_text.yview() == _scroll
          and app.report_outline.curselection() == (1,))
    _saved_item = dict(app._report_items["2"])
    app._show_report({"id": 2, "path": _saved_item["report_path"], "content": _first_text})
    app.report_outline.selection_set(1)
    app._report_jump()
    _same_scroll = app.report_text.yview()
    app._show_report(_saved_item)
    check("同一生成结果从历史补全日期且保持阅读位置", "2026-09-25 00:00 — 2026-09-26 00:00" in app.v_report_meta.get()
          and app.report_text.yview() == _same_scroll)
    Path(_saved_item["report_path"]).write_text("<p>fixture report</p>", encoding="utf-8")
    app._show_report(_saved_item)
    check("同一摘要文件恢复后更新打开按钮且不重排正文", app.btn_open_report.instate(["!disabled"])
          and app.report_text.yview() == _same_scroll)
    with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as _copy:
        app._copy_report()
        check("复制保留全部原始摘要", _copy.call_args.args == (_first_text,))
    app.report_history.selection_set("detail-1")
    app._report_selected()
    check("点击历史元信息也能读取旧纯正文", _older_text in app.report_text.get("1.0", "end")
          and not app._report_outline and not app.report_text.tag_ranges("card0"))
    app._render_report_history(app._report_history_seq, list(app._report_items.values()), "")
    check("刷新历史列表保留所选旧摘要", app.report_history.selection() == ("1",)
          and _older_text in app.report_text.get("1.0", "end"))
    _displayed = app.report_text.get("1.0", "end")
    app._render_report_history(app._report_history_seq - 1, [], "")
    check("过期历史响应不覆盖当前摘要", app.report_text.get("1.0", "end") == _displayed
          and bool(app.report_history.get_children()))
    app._render_report_history(app._report_history_seq, [], "测试读取失败")
    check("历史读取失败保留已展示正文", app.report_text.get("1.0", "end") == _displayed
          and "读取失败" in app.v_report_history.get())
    _old_items = list(app._report_items.values())
    app._report_history_busy = True
    _new_path = str(TEST_ROOT / "new.html")
    app._show_report({"path": _new_path, "content": "# 刚生成的假摘要\n\n## 新主题\n新的内容。"})
    app.refresh_report_history(preferred_path=_new_path)
    app._render_report_history(app._report_history_seq, _old_items, "")
    check("新生成遇到旧列表读取不会被覆盖并补刷新", "刚生成的假摘要" in app.report_text.get("1.0", "end")
          and app._report_history_busy and not app._report_pending_path)
    check("查看、切换、目录和复制不请求网络", not _network.called)
check("本地查看不改写摘要数据库", _history_db.read_bytes() == _before_db)
app.nb.select(app.report_tab)
root.geometry("820x560")
root.update_idletasks()
check("最小窗口文件路径按正文宽度换行", int(app.report_path_label.cget("wraplength"))
      <= app.report_path_label.master.winfo_width() - 14)

root.update()
resources.close()

print()
if fails:
    print(f"存在 {len(fails)} 项失败: {fails}")
    raise SystemExit(1)
print("全部通过")
