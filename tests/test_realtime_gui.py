"""实时消息界面行为回归：仅合成消息和真实 Tk 控件，无配置/凭据/网络读取。"""
from __future__ import annotations

import json
import queue
import sys
import threading
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from tkinter import ttk
from tkinter import font as tkfont
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx.service_process import ServiceProcess
from msgx import prefs
from msgx.gui import App
from msgx.message_keywords import compile_rules
from msgx.store import Store
from msgx.models import parse_onebot_event


BEIJING = timezone(timedelta(hours=8))
DAY = datetime(2026, 9, 30, tzinfo=BEIJING)


def sample_payload():
    """包含同名不同群、多图各自 OCR 和长正文的独立输入样本。"""
    start = int(DAY.timestamp())
    image = {
        "id": 201, "media_path": "synthetic-image-a.png", "media_state": "ready",
        "ocr_text": "第一张图片：控制实验条件后再比较结果。", "vision_text": "",
        "vision_state": "skipped", "include_vision": 0,
    }
    return {
        "items": [
            {"id": 3, "ts": start + 38000, "group_id": "1001", "group_name": "模型讨论群",
             "sender_name": "甲", "text": "今天比较两组实验结果。\n" + "先核对输入条件，再核对结果。\n" * 50,
             "media_state": "none", "received_by": "示例账号", "has_media": 0},
            {"id": 2, "ts": start + 37900, "group_id": "1002", "group_name": "同名交流群",
             "sender_name": "乙", "text": "[图片][图片]", "media_state": "filtered",
             "received_by": "示例账号", "has_media": 1,
             "images": [image, {**image, "id": 202, "media_path": "synthetic-image-b.png",
                                "ocr_text": "第二张图片：学习计划与记录。",
                                "vision_text": "一张学习进度表，各列对应日期和任务。",
                                "vision_state": "done", "include_vision": 1}]},
            {"id": 1, "ts": start + 37800, "group_id": "1003", "group_name": "同名交流群",
             "sender_name": "丙", "text": "这是第三个群的消息。", "has_media": 0,
             "media_state": "none", "received_by": "示例账号"},
        ],
        "activity": {
            "date": "2026-09-30", "window_start": start, "window_end": start + 86400,
            "groups": [
                {"group_id": "1002", "group_name": "同名交流群", "count": 358, "last_ts": start + 37900},
                {"group_id": "1001", "group_name": "模型讨论群", "count": 206, "last_ts": start + 38000},
                {"group_id": "1003", "group_name": "同名交流群", "count": 41, "last_ts": start + 37800},
            ],
        },
    }


class RealtimeGuiTests(unittest.TestCase):
    def test_manual_refresh_passes_activity_cache_bypass(self):
        with patch("msgx.ui.realtime.request_json", return_value={}) as request:
            self.app._fetch_messages(200, False, "", self.app.proc, ("1", 14), True)
        self.assertEqual(request.call_args.kwargs["query"]["activity_refresh"], "1")

    def test_group_operation_service_switch_unlocks_ui_without_replay(self):
        panel = self.app.group_operations
        panel.job_id, panel.job_proc = "existing-job", self.app.proc
        panel._enabled(False)
        self.app.service.proc = object()
        with patch.object(panel, "request") as request:
            panel._poll()
            request.assert_not_called()
        self.assertFalse(panel.busy)
        self.assertEqual(str(panel.history_button["state"]), "normal")
        self.assertEqual(str(panel.cancel_button["state"]), "disabled")
        self.assertIn("读取最近记录", panel.status.get())

    def test_context_selection_is_fixed_and_stale_results_are_discarded(self):
        app = self.app
        rows = sample_payload()["items"]
        app._rt_context_id, app._rt_context_seq = 2, 5
        app._accept_message_context((4, 1), rows[:1], "")
        self.assertEqual(app.rt.get_children(), ())
        app._accept_message_context((5, 2), rows, "")
        self.assertEqual(app.rt.selection(), ("2:201",))
        self.assertIn("历史上下文", app.v_rt_status.get())
        app._accept_messages(app._rt_request_key(), app.proc, {"items": [], "activity": sample_payload()["activity"]})
        self.assertTrue(app.rt.exists("2:201"))
        with patch.object(app, "refresh_messages") as refresh:
            app._return_to_live()
            refresh.assert_called_once()
        self.assertIsNone(app._rt_context_id)
        self.assertEqual(str(app.btn_rt_live["state"]), "disabled")

    def test_click_keyword_starts_context_read_without_api(self):
        app = self.app
        store = Store(Path(self.temp.name)/"test.db")
        try:
            event = {"post_type": "message", "message_type": "group", "group_id": "42", "user_id": "200", "self_id": "100",
                     "message_id": "1", "time": 100, "message": "关键词"}
            row_id = store.insert_message(parse_onebot_event(event, "100"))
            row = store.recent_messages()[0]
        finally:
            store.close()
        app._rt_keyword_rows = {str(row_id): row}
        app.rt_keywords.insert("", "end", iid=str(row_id))
        app.rt_keywords.selection_set(str(row_id))
        app._keyword_selected()
        kind, data = app.events.get(timeout=3)
        self.assertEqual(kind, "message_context")
        app._accept_message_context(*data)
        self.assertEqual(app.rt.selection(), (str(row_id),))
        sequence = app._rt_context_seq
        app._keyword_selected()
        self.assertEqual(app._rt_context_seq, sequence)

    @staticmethod
    def _find(widget, kind):
        found = []
        for child in widget.winfo_children():
            if isinstance(child, kind):
                found.append(child)
            found.extend(RealtimeGuiTests._find(child, kind))
        return found

    def test_broadcast_confirmation_defaults_to_no_selection_and_sends_only_checked(self):
        panel = self.app.group_operations
        preview = {"token": "token-once", "kind": "broadcast", "account": "100", "excluded": ["33"],
                   "groups": [{"group_id": "11", "group_name": "同名"}, {"group_id": "22", "group_name": "同名"}], "text": "完整正文\n下一行"}
        with patch.object(panel, "request") as request:
            panel.show_confirmation(preview)
            body = self._find(panel.window, tk.Text)[0]
            self.assertEqual(body.get("1.0", "end-1c"), "完整正文\n下一行")
            labels = " ".join(str(widget.cget("text")) for widget in self._find(panel.window, ttk.Label))
            self.assertIn("QQ 100", labels)
            self.assertIn("33", labels, "不属于当前账号的统计群仍要显示出来")
            self.assertEqual([str(widget.cget("text")) for widget in self._find(panel.window, ttk.Checkbutton)
                              if str(widget.cget("text")).startswith("同名")],
                             ["同名（11）", "同名（22）"], "每个群都要单独列成可勾选项")
            self.assertEqual(panel._group_order, ["11", "22"])
            self.assertEqual(panel._selected_groups(), [], "默认一个群都不预选")
            self.assertEqual(str(panel._confirm_button["state"]), "disabled")
            panel._ack_check.invoke()
            self.assertEqual(str(panel._confirm_button["state"]), "disabled", "只勾核对、没勾群时不许发")
            panel._confirm_button.invoke()
            request.assert_not_called()
            choice = next(c for c in self._find(panel.window, ttk.Checkbutton) if "（22）" in str(c["text"]))
            choice.invoke()
            self.assertFalse(panel._ack.get(), "更改范围后必须再次核对")
            self.assertEqual(str(panel._confirm_button["state"]), "disabled")
            panel._ack_check.invoke()
            self.assertIn("1 个群", str(panel._confirm_button["text"]))
            panel._confirm_button.invoke()
            request.assert_called_once_with("confirm", {"token": "token-once", "confirmed": True, "groups": ["22"]})
            self.assertNotEqual(self.app.prefs.get("broadcast_groups"), ["22"])
            job = {"id": "fixture", "kind": "broadcast", "account": "100", "state": "completed", "groups": [
                {"group_id": "22", "group_name": "同名", "state": "sent"}]}
            panel.receive(panel.page.proc, "confirm", {"ok": True, "result": job})
            self.assertEqual(self.app.prefs.get("broadcast_groups"), ["22"], "只记住服务接受的群")

    def test_broadcast_confirmation_restores_last_selection(self):
        panel = self.app.group_operations
        self.app.prefs = {**self.app.prefs, "broadcast_groups": ["22", "99"]}
        preview = {"token": "restore", "kind": "broadcast", "account": "100", "excluded": [],
                   "groups": [{"group_id": "11", "group_name": "甲"}, {"group_id": "22", "group_name": "乙"}], "text": "正文"}
        panel.show_confirmation(preview)
        self.assertEqual(panel._selected_groups(), ["22"], "只恢复仍在候选里的群")
        buttons = [str(c["text"]) for c in self._find(panel.window, ttk.Button)]
        self.assertNotIn("全选", buttons)
        panel._clear_selection()
        self.assertEqual(panel._selected_groups(), [])

    def test_cancel_confirmation_never_submits(self):
        panel = self.app.group_operations
        preview = {"token": "cancel", "kind": "leave", "account": "100", "excluded": [], "history_policy": "retain", "message_count": 12,
                   "groups": [{"group_id": "11", "group_name": "测试群"}], "text": ""}
        with patch.object(panel, "request") as request:
            panel.show_confirmation(preview)
            widgets = [child for frame in panel.window.winfo_children() for child in frame.winfo_children()]
            cancel = next(child for child in widgets if isinstance(child, ttk.Button) and str(child["text"]) == "取消")
            cancel.invoke()
            request.assert_not_called()
            self.assertFalse(panel.busy)

    def test_legacy_service_cannot_offer_history_preserving_leave(self):
        panel = self.app.group_operations
        with patch.object(panel, "request") as request:
            panel.show_confirmation({"kind":"leave","groups":[{"group_id":"11","group_name":"测试群"}]})
            self.assertIsNone(panel.window)
            self.assertIn("保留历史", self.app.status.get())
            request.assert_not_called()

    def test_finished_broadcast_status_shows_counts_only_and_keeps_reason_in_table(self):
        panel = self.app.group_operations
        job = {"id": "job-1", "account": "100", "state": "partial", "kind": "broadcast", "created_at": 0,
               "note": "共 26 个群：成功 12 个，明确失败 1 个，未发送 13 个；失败群不会自动重发，原因见下表",
               "groups": [
                   {"group_id": "11", "group_name": "甲", "state": "sent", "message_id": "900"},
                   {"group_id": "22", "group_name": "乙", "state": "failed", "error": "send_group_msg 调用失败：retcode 1200 · EventChecker Failed"},
                   {"group_id": "33", "group_name": "丙", "state": "not_sent", "error": "操作停止"}]}
        panel.receive(self.app.proc, "status", {"ok": True, "result": job})
        text = panel.status.get()
        self.assertIn("明确失败 1 个", text)
        self.assertNotIn("成功 12/26", text, "结束状态不再重复写一次成功数")
        self.assertNotIn("retcode", text, "协议原始响应不能出现在状态栏")
        self.assertEqual(str(panel.cancel_button["state"]), "disabled")
        detail = panel.results.item(panel.results.get_children()[1], "values")[3]
        self.assertIn("retcode 1200", detail, "逐群失败原因仍可在表格里核对")

    def setUp(self):
        guard = patch("msgx.local_client.urllib.request.build_opener", side_effect=AssertionError("test must not access network"))
        guard.start()
        self.addCleanup(guard.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        ttk.Style(self.root).theme_use("clam")
        self.app = App.__new__(App)
        self.app.service = ServiceProcess()
        app = self.app
        app.root = self.root
        app.cfg = {"onebot": {"http_port": 1}}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        app.cfg["app"] = {"db_path": str(Path(self.temp.name) / "test.db")}
        app.prefs = {"message_keywords": [], "filters": {"blocked_senders": []}}
        app.prefs_file = Path(self.temp.name) / "prefs.yaml"
        app.events = queue.Queue()
        app.service.proc = object()
        app.status = tk.StringVar(master=self.root)
        app.nb = ttk.Notebook(self.root)
        app.nb.pack(fill="both", expand=True)
        app._rt_busy = False
        app._rt_rows = {}
        app._rt_actions = set()
        app._build_realtime_tab(app.nb)
        self.root.update()

    def tearDown(self):
        self.root.destroy()

    def render(self, payload=None):
        self.app._accept_messages(self.app._rt_request_key(), self.app.proc,
                                  sample_payload() if payload is None else payload)
        self.root.update()

    def select(self, ident):
        self.app.rt.selection_set(ident)
        self.app._on_rt_select()
        with patch.object(self.app.rt, "identify_row", return_value=ident), \
                patch.object(self.app.rt, "identify_column", return_value="#4"):
            self.app._on_rt_click(SimpleNamespace(x=1, y=1))
        self.root.update()

    def detail(self):
        return self.app.rt_detail.get("1.0", "end-1c")

    def test_table_previews_each_images_best_saved_text_without_extra_columns(self):
        self.render()
        app = self.app
        self.assertNotIn("ocr", app.rt.cget("columns"))
        self.assertNotIn("vision", app.rt.cget("columns"))
        self.assertEqual(app.rt.get_children(), ("3", "2:201", "2:202", "1"))
        self.assertIn("今天比较两组实验结果", app.rt.set("3", "text"))
        self.assertEqual(app.rt.set("2:201", "text"), "[图片] OCR:第一张图片：控制实验条件后再比较结果。")
        self.assertEqual(app.rt.set("2:202", "text"), "[图片] 语义:一张学习进度表，各列对应日期和任务。")
        self.assertNotIn("学习计划与记录", app.rt.set("2:202", "text"))
        self.assertEqual(app.rt.set("2:201", "image"), "打开")
        self.assertIn("识别", app.rt.set("2:201", "recognize"))

    def test_keywords_use_full_text_and_each_image_results_and_keep_related_red(self):
        app = self.app
        app._rt_keyword_rules = compile_rules(["记录", "re:实验结果$", "学习进度表"])
        payload = sample_payload()
        payload["items"][0]["text"] = "普通文字" * 300 + "实验结果"
        payload["items"][0]["relation"] = "reply"
        with patch.object(app, "_refresh_keyword_messages"):
            self.render(payload)
        self.assertIn("keyword", app.rt.item("3", "tags"))
        self.assertIn("related", app.rt.item("3", "tags"))
        self.assertIn("keyword", app.rt.item("2:201", "tags"))
        self.assertIn("keyword", app.rt.item("2:202", "tags"))
        self.assertNotIn("keyword", app.rt.item("1", "tags"))
        self.assertEqual(str(app.rt.tag_configure("keyword", "background")), "#fff2a8")
        self.assertEqual(str(app.rt.tag_configure("related", "foreground")), "#c62828")

    def test_keyword_collection_details_survive_refresh_and_reject_old_rules(self):
        app = self.app
        app._rt_keyword_rules = compile_rules(["控制实验"])
        key = app._keyword_request_key()
        app._accept_keyword_messages(key, sample_payload()["items"][1:2], "")
        app.rt_keywords.selection_set("2")
        app._keyword_selected()
        self.root.update()
        self.assertIn("控制实验", self.detail())
        self.assertIn("学习进度表", self.detail())
        with patch.object(app, "_refresh_keyword_messages"):
            self.render()
        self.assertIn("控制实验", self.detail())
        app._rt_keyword_rules = compile_rules(["新的规则"])
        with patch.object(app, "_refresh_keyword_messages") as refresh:
            app._accept_keyword_messages(key, [], "")
            refresh.assert_called_once()
        self.assertEqual(app.rt_keywords.get_children(), ("2",))

    def test_keyword_configuration_validates_before_save_and_has_success_feedback(self):
        app = self.app
        app._configure_message_keywords()
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        widgets = list(descendants(app.keyword_window))
        editor = next(w for w in widgets if isinstance(w, tk.Text))
        save = next(w for w in widgets if isinstance(w, ttk.Button) and w.cget("text") == "保存并生效")
        editor.insert("1.0", "Codex\nre:[")
        save.invoke()
        self.assertFalse(app.prefs_file.exists())
        self.assertEqual(app._rt_keyword_rules, ())
        self.assertTrue(any("第 2 行" in self.root.getvar(w.cget("textvariable"))
                            for w in widgets if isinstance(w, ttk.Label) and w.cget("textvariable")))
        editor.delete("1.0", "end")
        editor.insert("1.0", "Codex\nre:额度|限流\nCodex\n\n")
        with patch.object(app, "_refresh_keyword_messages"):
            save.invoke()
        saved = prefs.load_raw(app.prefs_file)
        self.assertEqual(saved["message_keywords"], ["Codex", "re:额度|限流"])
        self.assertEqual(saved["filters"], app.prefs["filters"])
        self.assertIn("保存成功", app.status.get())
        editor.delete("1.0", "end")
        save.invoke()
        self.assertEqual(app.rt_keywords.get_children(), ())
        self.assertEqual(prefs.load_raw(app.prefs_file)["message_keywords"], [])

    def test_keyword_pagination_and_failure_preserve_results(self):
        app = self.app
        app._rt_keyword_rules = compile_rules(["消息"])
        row = sample_payload()["items"][0]
        rows = [{**row, "id": n, "text": "命中消息"} for n in range(201)]
        app._accept_keyword_messages(app._keyword_request_key(), rows, "")
        self.assertEqual(len(app.rt_keywords.get_children()), 200)
        self.assertEqual(str(app.btn_keyword_next.cget("state")), "normal")
        with patch.object(app, "_refresh_keyword_messages"):
            app.btn_keyword_next.invoke()
        self.assertEqual(app._rt_keyword_offset, 200)
        app._accept_keyword_messages(app._keyword_request_key(), rows[200:], "")
        self.assertEqual(str(app.btn_keyword_prev.cget("state")), "normal")
        self.assertEqual(str(app.btn_keyword_next.cget("state")), "disabled")
        app._accept_keyword_messages(app._keyword_request_key(), [], "测试读取失败")
        self.assertEqual(app.rt_keywords.get_children(), ("200",))
        self.assertIn("失败", app.v_rt_keywords.get())

    def test_background_keywords_query_saved_messages_even_when_service_is_stopped(self):
        app = self.app
        store = Store(app.cfg["app"]["db_path"], filters={"blocked_senders": []})
        try:
            msg = parse_onebot_event({"post_type": "message", "message_type": "group", "self_id": "100",
                                      "group_id": "1", "user_id": "200", "message_id": "1", "time": 1000,
                                      "message": "关键消息"}, "100")
            ident = store.insert_message(msg)
        finally:
            store.close()
        app.service.proc = None
        app._rt_keyword_rules = compile_rules(["关键"])
        app.refresh_messages()
        self.assertIn("正在检索", app.v_rt_keywords.get())
        kind, value = app.events.get(timeout=5)
        self.assertEqual(kind, "keyword_messages")
        # 后台只回传结果，界面必须由主线程接收后才更新。
        self.assertEqual(app.rt_keywords.get_children(), ())
        app._accept_keyword_messages(*value)
        self.assertEqual(app.rt_keywords.get_children(), (str(ident),))

    def test_caption_and_saved_ocr_preview_are_single_line_and_do_not_change_source(self):
        payload = sample_payload()
        message = payload["items"][1]
        message["text"] = "看看这个\n实验结果[图片][图片]"
        message["images"][0]["ocr_text"] = "甲行\n乙行\t结论"
        before = json.dumps(payload, ensure_ascii=False)
        with patch.object(self.app, "_start_rt_action") as action:
            self.render(payload)
            self.assertEqual(self.app.rt.set("2:201", "text"), "看看这个 实验结果 [图片] OCR:甲行 乙行 结论")
            action.assert_not_called()
        self.assertEqual(json.dumps(payload, ensure_ascii=False), before)
        self.select("2:201")
        self.assertIn(message["text"], self.detail())
        self.assertIn("甲行\n乙行\t结论", self.detail())

    def test_long_image_preview_retains_ocr_and_full_detail(self):
        payload = sample_payload()
        message = payload["items"][1]
        message["text"] = "长正文" * 150 + "[图片]"
        message["images"][0]["ocr_text"] = "识别文字" * 150 + "末尾信息"
        self.render(payload)
        preview = self.app.rt.set("2:201", "text")
        self.assertIn("[图片] OCR:识别文字", preview)
        self.assertTrue(preview.endswith("…"))
        self.assertLessEqual(len(preview), 300)
        self.select("2:201")
        self.assertIn(message["text"], self.detail())
        self.assertIn(message["images"][0]["ocr_text"], self.detail())

    def test_image_without_ocr_keeps_placeholder_until_result_arrives(self):
        payload = sample_payload()
        message = payload["items"][1]
        message["text"] = "[图片]"
        message["images"] = message["images"][:1]
        message["images"][0]["ocr_text"] = " \n\t"
        self.render(payload)
        self.assertEqual(self.app.rt.set("2:201", "text"), "[图片]")
        self.select("2:201")
        message["images"][0]["ocr_text"] = "稍后完成的 OCR"
        self.render(payload)
        self.assertEqual(self.app.rt.selection(), ("2:201",))
        self.assertEqual(self.app.rt.set("2:201", "text"), "[图片] OCR:稍后完成的 OCR")
        self.assertIn("稍后完成的 OCR", self.detail())

    def test_shared_details_show_complete_text_and_each_image_recognition(self):
        self.render()
        self.select("3")
        self.assertIn(sample_payload()["items"][0]["text"].strip(), self.detail())
        self.assertEqual(self.app.rt_bottom.select(), str(self.app.rt_details_tab))
        self.select("2:201")
        self.assertIn("[图片][图片]", self.detail())
        self.assertIn("第一张图片：控制实验条件", self.detail())
        self.assertNotIn("第二张图片：学习计划", self.detail())
        self.select("2:202")
        self.assertIn("第二张图片：学习计划", self.detail())
        self.assertIn("一张学习进度表", self.detail())
        self.assertNotIn("第一张图片：控制实验条件", self.detail())

    def test_default_activity_counts_are_independent_of_visible_message_limit(self):
        self.app.v_rt_limit.set("1")
        payload = sample_payload()
        payload["items"] = payload["items"][:1]
        self.render(payload)
        self.assertEqual(self.app.rt_bottom.select(), str(self.app.rt_activity_tab))
        values = [self.app.rt_activity.item(row, "values") for row in self.app.rt_activity.get_children()]
        self.assertEqual(len(values), 3)
        self.assertIn("358", values[0])
        self.assertIn("206", values[1])
        self.assertIn("41", values[2])
        self.assertIn("未过滤", self.app.v_rt_activity_status.get())

    def test_refresh_preserves_selected_message_details_scroll_and_activity_tab(self):
        self.root.deiconify()
        self.root.geometry("1040x650")
        self.render()
        self.select("3")
        self.app.rt_detail.yview_moveto(.65)
        self.root.update()
        before = self.app.rt_detail.yview()
        self.assertGreater(before[0], 0)
        self.render()
        self.assertEqual(self.app.rt.selection(), ("3",))
        self.assertEqual(self.app.rt_bottom.select(), str(self.app.rt_details_tab))
        self.assertAlmostEqual(self.app.rt_detail.yview()[0], before[0], places=5)
        self.app.rt_bottom.select(self.app.rt_activity_tab)
        self.render()
        self.assertEqual(self.app.rt_bottom.select(), str(self.app.rt_activity_tab))

    def test_empty_day_and_zero_messages_do_not_leave_old_details(self):
        self.render()
        self.select("3")
        payload = sample_payload()
        payload["items"] = []
        payload["activity"]["groups"] = []
        self.render(payload)
        self.assertEqual(self.app.rt.get_children(), ())
        self.assertEqual(self.app.rt_activity.get_children(), ())
        self.assertNotIn("今天比较两组实验结果", self.detail())

    def test_read_failure_does_not_falsely_replace_activity_with_zero(self):
        self.render()
        before = [self.app.rt_activity.item(row, "values") for row in self.app.rt_activity.get_children()]
        self.app._render_messages(None)
        self.root.update()
        after = [self.app.rt_activity.item(row, "values") for row in self.app.rt_activity.get_children()]
        self.assertEqual(after, before)
        self.assertIn("失败", self.app.v_rt_status.get())

    def test_activity_trend_uses_compact_group_number_and_only_redraws_changed_series(self):
        payload = sample_payload()
        payload["activity"]["trend"] = {"group_id": "1002", "group_name": "同名交流群", "days": 7,
                                         "dates": ["2026-09-24", "2026-09-25", "2026-09-26"],
                                         "counts": [5, 0, 3], "note": "保留数据；0不代表真实零活跃"}
        self.render(payload)
        self.assertEqual(self.app.rt_activity.item("1002", "values")[:2], ("同名交流群", "1002"))
        self.assertLessEqual(self.app.rt_activity.column("id", "width"), 110)
        self.assertEqual(self.app.rt_activity_chart.series["counts"], [5, 0, 3])
        self.assertIn("0不代表", self.app.rt_activity_chart.note.cget("text"))
        with patch.object(self.app.rt_activity_chart, "_draw") as draw:
            self.render(payload)
        draw.assert_not_called()

    def test_removed_current_group_disappears_from_filter_and_older_trend_result_is_ignored(self):
        self.render()
        self.app._rt_group_id = "1002"
        self.app.v_rt_group.set("同名交流群 (1002)")
        payload = sample_payload()
        payload["activity"]["groups"] = [payload["activity"]["groups"][1]]
        self.app._render_activity(payload["activity"])
        self.assertEqual(self.app._rt_group_id, "")
        self.assertNotIn("1002", self.app._rt_group_labels.values())
        self.app.v_activity_days.set("30")
        payload["_activity_key"] = ("", 7)
        with patch.object(self.app, "_render_activity") as render:
            self.render(payload)
        render.assert_not_called()

    def test_image_screening_explains_score_and_prevents_duplicate_running_request(self):
        payload = sample_payload()
        payload["items"][1]["images"][0].update(screen_score=82, screen_state="done",
                                               screen_reason="包含技术报错与上下文求助", auto_state="running")
        self.render(payload)
        self.select("2:201")
        self.assertIn("初筛:82", self.app.rt.item("2:201", "values")[3])
        self.assertIn("本地重要度：82/100", self.detail())
        self.assertIn("包含技术报错", self.detail())
        self.assertIn("自动分析状态：正在分析", self.detail())
        columns = list(self.app.rt.cget("columns"))
        with patch.object(self.app.rt, "identify_row", return_value="2:201"), \
                patch.object(self.app.rt, "identify_column", return_value=f"#{columns.index('recognize') + 1}"), \
                patch.object(self.app, "_start_rt_action") as action:
            self.app._on_rt_click(SimpleNamespace(x=1, y=1))
        action.assert_not_called()
        self.assertIn("避免重复调用", self.app.status.get())

    def test_picture_actions_keep_image_identity_after_column_removal(self):
        self.render()
        app = self.app
        columns = list(app.rt.cget("columns"))
        event = SimpleNamespace(x=1, y=1)
        with patch.object(app.rt, "identify_row", return_value="2:201"), \
                patch.object(app.rt, "identify_column", return_value=f"#{columns.index('recognize') + 1}"), \
                patch.object(app, "_start_rt_action") as action:
            app._on_rt_click(event)
            action.assert_called_once_with("201", "vision", {})
        with patch.object(app.rt, "identify_row", return_value="2:202"), \
                patch.object(app.rt, "identify_column", return_value=f"#{columns.index('include') + 1}"), \
                patch.object(app, "_start_rt_action") as action:
            app._on_rt_click(event)
            action.assert_called_once_with("202", "summary-include", {"include": False})

    def test_same_name_groups_and_picture_filter_are_combined_by_group_id(self):
        self.render()
        app = self.app
        labels = list(app.cb_rt_group.cget("values"))
        group_a = next(label for label in labels if "1002" in label)
        group_b = next(label for label in labels if "1003" in label)
        self.assertNotEqual(group_a, group_b)
        with patch.object(app, "refresh_messages") as refresh:
            app.v_rt_group.set(group_a)
            app._on_rt_group_changed()
            refresh.assert_called_once()
        self.assertEqual(app._rt_request_key(), (200, False, "1002"))
        self.assertEqual(app.rt.get_children(), ())
        payload = sample_payload()
        payload["items"] = [row for row in payload["items"] if row["group_id"] == "1002"]
        self.render(payload)
        self.assertEqual(app.v_rt_group.get(), group_a)
        self.assertEqual(app.rt.get_children(), ("2:201", "2:202"))
        with patch.object(app, "refresh_messages"):
            app.v_rt_filter.set("仅看图片")
            app._on_rt_filter_changed()
        self.assertEqual(app._rt_request_key(), (200, True, "1002"))
        with patch.object(app, "refresh_messages"):
            app.rt_activity.selection_set("1003")
            app._on_rt_activity_click()
        self.assertEqual(app._rt_request_key(), (200, True, "1003"))
        self.assertEqual(app.v_rt_group.get(), group_b)
        with patch.object(app, "refresh_messages"):
            app.v_rt_group.set("全部群")
            app._on_rt_group_changed()
        self.assertEqual(app._rt_request_key(), (200, True, ""))

    def test_stale_filter_or_process_result_never_replaces_current_rows(self):
        self.render()
        app = self.app
        key = app._rt_request_key()
        old_proc = app.proc
        payload = sample_payload()
        payload["items"] = [payload["items"][1]]
        with patch.object(app, "refresh_messages") as refresh:
            app.v_rt_group.set(next(label for label in app._rt_group_labels if "1002" in label))
            app._on_rt_group_changed()
            refresh.reset_mock()
            app._accept_messages(key, old_proc, sample_payload())
            self.assertEqual(app.rt.get_children(), ())
            refresh.assert_called_once()
        self.render(payload)
        current_rows = app.rt.get_children()
        app.service.proc = object()
        with patch.object(app, "refresh_messages") as refresh:
            app._accept_messages(app._rt_request_key(), old_proc, sample_payload())
            refresh.assert_called_once()
        self.assertEqual(app.rt.get_children(), current_rows)

    def test_fetch_sends_group_and_image_filters_in_one_request(self):
        app = self.app
        response = Mock()
        response.read.return_value = json.dumps(sample_payload()).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = context
        with patch("msgx.local_client.urllib.request.build_opener", return_value=opener):
            app._fetch_messages(13, True, "1002", app.proc)
        url = opener.open.call_args.args[0].full_url
        self.assertEqual(parse_qs(urlsplit(url).query), {"limit": ["13"], "images": ["1"], "group_id": ["1002"]})
        kind, (key, proc, payload) = app.events.get_nowait()
        self.assertEqual(kind, "messages")
        self.assertEqual(key, (13, True, "1002"))
        self.assertIs(proc, app.proc)
        self.assertEqual(payload, sample_payload())

    def test_incremental_refresh_keeps_selection_scroll_and_only_updates_changed_row(self):
        app = self.app
        first = sample_payload()["items"][0]
        rows = [{**first, "id": i, "text": f"消息 {i}"} for i in range(200, 0, -1)]
        app._render_messages(rows)
        self.root.geometry("1100x650")
        self.root.deiconify()
        self.root.update()
        app.rt.selection_set("100")
        app.rt.yview_moveto(0.4)
        self.root.update()
        scroll = app.rt.yview()
        with patch.object(app.rt, "delete", wraps=app.rt.delete) as deleted, \
                patch.object(app.rt, "insert", wraps=app.rt.insert) as inserted, \
                patch.object(app.rt, "item", wraps=app.rt.item) as changed:
            app._render_messages(rows)
            self.assertEqual(deleted.call_count, 0)
            self.assertEqual(inserted.call_count, 0)
            self.assertEqual(changed.call_count, 0)
            app._render_messages([{**row, "text": "更新后的正文"} if row["id"] == 100 else row for row in rows])
            self.assertEqual(changed.call_count, 1)
        self.assertEqual(app.rt.selection(), ("100",))
        self.assertAlmostEqual(app.rt.yview()[0], scroll[0], delta=1 / len(rows))
        app._render_messages([{**first, "id": 201, "text": "新消息"}, *rows[:-1]])
        self.assertEqual(app.rt.selection(), ("100",))
        self.assertEqual(app.rt.get_children()[0], "201")

    def test_small_window_keeps_readable_body_width_and_complete_time_column(self):
        self.root.deiconify()
        self.root.geometry("820x560")
        self.render()
        app = self.app
        self.assertGreaterEqual(app.rt.column("text", "width"), 180)
        font = tkfont.Font(root=self.root, font=ttk.Style(self.root).lookup("Treeview", "font"))
        self.assertGreaterEqual(app.rt.column("time", "width"), font.measure("09-30 10:33:20") + 8)
        self.assertGreaterEqual(app.rt_bottom.winfo_height(), 140)
        self.assertGreaterEqual(app.cb_rt_group.winfo_width(), 100)
        self.assertLess(app.rt.xview()[1], 1)
        app.rt.xview_moveto(1)
        self.root.update()
        for column in ("image", "recognize", "include", "account"):
            x, _, width, _ = app.rt.bbox("3", column)
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(x + width, app.rt.winfo_width())


    def test_image_semantics_replace_ocr_preview_and_waiting_is_visible(self):
        rows = sample_payload()["items"]
        picture = next(row for row in rows if row.get("images"))
        image = picture["images"][0]
        image.update(vision_text="模型已理解的关键语义", ocr_text="原始OCR证据", auto_state="waiting",
                     auto_ready_at=picture["ts"] + 900)
        self.app._render_messages(rows)
        iid = f"{picture['id']}:{image['id']}"
        preview = self.app.rt.set(iid, "text")
        self.assertIn("语义:模型已理解的关键语义", preview)
        self.assertNotIn("原始OCR证据", preview)
        self.assertIn("待分析", preview)
        self.app._show_message_detail(self.app._rt_rows[iid])
        detail = self.app.rt_detail.get("1.0", "end-1c")
        self.assertIn("原始OCR证据", detail)
        self.assertIn("最早分析时间", detail)


    def test_only_api_attempt_or_saved_semantics_get_green_tag(self):
        rows = sample_payload()["items"]
        picture = next(row for row in rows if row.get("images"))
        first, second = picture["images"]
        first.update(vision_requested_at=picture["ts"], vision_text="", vision_state="failed")
        second.update(vision_requested_at=0, vision_text="", auto_state="waiting")
        picture["relation"] = "reply"
        self.app._render_messages(rows)
        first_iid, second_iid = (f"{picture['id']}:{image['id']}" for image in (first, second))
        self.assertIn("image_api", self.app.rt.item(first_iid, "tags"))
        self.assertIn("related", self.app.rt.item(first_iid, "tags"))
        self.assertNotIn("image_api", self.app.rt.item(second_iid, "tags"))
        self.assertEqual(str(self.app.rt.tag_configure("image_api", "background")), "#dff3e5")


if __name__ == "__main__":
    unittest.main(verbosity=2)
