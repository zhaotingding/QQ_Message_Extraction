"""首屏只读查询与群/发送者组合筛选，使用隔离历史库。"""
import contextlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "desktop")]
import messages_api
from msgx.store import Store


class MessageListView(unittest.TestCase):
    def test_related_filters_use_the_active_account_and_ignore_the_hidden_image_filter(self):
        from msgx.models import Msg
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(Store(Path(tmp) / "related.db")) as db:
            for mid, group, sender, quote in [("1", "11", "100", ""), ("2", "11", "200", "1"),
                                              ("3", "22", "100", ""), ("4", "22", "200", "3"),
                                              ("5", "11", "100", "")]:
                db.insert_message(Msg(group_id=group, msg_id=mid, ts=int(mid), sender_id=sender,
                                      text=mid, reply_to=quote), bot_uin="100")
            cfg = {"napcat": {"account": "100"}, "watch": {"groups": []}}
            ctx = SimpleNamespace(cfg=cfg, service_cfg=cfg, prefs_file=Path(tmp) / "prefs.yaml",
                                  read_store=lambda _: contextlib.closing(Store(db.db_path, readonly=True)))
            def read(**opts):
                args = {"view": "related", "images": True, "limit": 1, **opts}
                return [r["text"] for r in messages_api.handle(ctx, "messages.recent", args)["related"]]

            for live in (True, False):
                ctx.service_running = live
                ctx.cfg = {**cfg, "napcat": {"account": "999"}} if live else cfg
                self.assertEqual(read(relation="self"), ["5"])
                self.assertEqual(read(relation="reply"), ["4"])
                self.assertEqual(read(relation="reply", group_id="11", sender_id="200"), ["2"])
                self.assertEqual(read(relation="self", sender_id="200"), [])
                self.assertEqual(read(), ["5"])
                self.assertEqual(read(view="list", relation="reply"), [])
                with self.assertRaises(ValueError):
                    read(relation="undefined")

    def test_bridge_remembers_only_an_accepted_broadcast(self):
        import threading
        from unittest.mock import Mock
        from msgx import prefs
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(prefs_file=Path(tmp) / "settings.yaml", prefs_lock=threading.Lock(),
                                  cfg={"napcat": {"account": "100"}, "watch": {"groups": ["22", "11"]}},
                                  request=Mock(return_value={}))
            messages_api.handle(ctx, "messages.group-preview", {"kind": "broadcast", "text": "隔离预览", "interval_seconds": 30})
            ctx.request.assert_called_once_with("/groups/operations/preview", method="POST", timeout=35, payload={
                "kind": "broadcast", "account": "100", "watch_groups": ["11", "22"], "text": "隔离预览", "interval_seconds": 30})
            confirm = {"token": "fixture", "confirmed": True, "groups": ["22"]}
            messages_api.handle(ctx, "messages.group-confirm", confirm)
            self.assertFalse(prefs.load(ctx.prefs_file).get("broadcast_groups"))
            ctx.request.return_value = {"result": {"kind": "broadcast", "groups": [{"group_id": "22"}]}}
            messages_api.handle(ctx, "messages.group-confirm", confirm)
            ctx.request.assert_called_with("/groups/operations/confirm", method="POST", payload=confirm, timeout=35)
            self.assertEqual(prefs.load(ctx.prefs_file)["broadcast_groups"], ["22"])

    def test_open_image_requires_a_local_image_record(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp, patch.object(messages_api, "open_path") as opened:
            store = Mock()
            ctx = SimpleNamespace(read_store=lambda: contextlib.nullcontext(store))
            image = Path(tmp) / "fixture.png"
            image.touch()
            store.get_image.return_value = {"media_path": str(image)}
            self.assertTrue(messages_api.handle(ctx, "messages.image-open", {"image_id": 1})["ok"])
            opened.assert_called_once_with(image.resolve())
            other = image.with_suffix(".txt")
            other.touch()
            store.get_image.return_value = {"media_path": str(other)}
            with self.assertRaisesRegex(ValueError, "扩展名"):
                messages_api.handle(ctx, "messages.image-open", {"image_id": 1})
            # 模拟 Windows 网络卷的解析结果，测试不访问任何网络位置。
            with patch.object(Path, "resolve", return_value=SimpleNamespace(drive=chr(92)*2+"fixture")):
                with self.assertRaisesRegex(ValueError, "本地原图"):
                    messages_api.handle(ctx, "messages.image-open", {"image_id": 1})
            self.assertEqual(opened.call_count, 1)

    def test_open_group_from_activity_and_read_archived_account_history(self):
        from msgx.models import Msg
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(Store(Path(tmp) / "groups.db")) as db:
            for who, mid, text in [("100","1","甲的历史"), ("200","2","乙的历史"), ("","3","旧库未记录接收账号")]:
                db.insert_message(Msg(group_id="11",msg_id=mid,ts=100+int(mid),text=text), "同名群", who)
            db.sync_account_groups("100", {"11":"同名群","22":"同名群"})
            db.sync_account_groups("200", {"11":"同名群"})
            cfg = {"napcat":{"account":"100"}, "watch":{"groups":["22"]}}
            @contextlib.contextmanager
            def reader(_cfg=None):
                with contextlib.closing(Store(db.db_path,readonly=True)) as view:
                    yield view
            ctx = SimpleNamespace(cfg=cfg,service_cfg=cfg,service_running=True,prefs_file=Path(tmp)/"prefs.yaml",read_store=reader)
            args = {"view":"list","group_id":"11","member_history":True}
            before = messages_api.handle(ctx,"messages.recent",args)
            self.assertEqual({r["text"] for r in before["items"]},{"甲的历史","旧库未记录接收账号"})
            db.mark_group_departed("100","11")
            ctx.service_running = False
            after = messages_api.handle(ctx,"messages.recent",{"view":"list","group_id":"11"})
            self.assertEqual([r["id"] for r in after["items"]],[r["id"] for r in before["items"]])
            self.assertTrue(all(r["departed"] for r in after["items"]))
            self.assertEqual([r["group_id"] for r in after["groups"] if r.get("departed")], ["11"])
            cfg["napcat"]["account"] = "200"
            other = messages_api.handle(ctx,"messages.recent",args)
            self.assertEqual({r["text"] for r in other["items"]},{"乙的历史","旧库未记录接收账号"})
            self.assertFalse(any(r.get("departed") for r in other["items"]))

    def test_old_page_uses_current_rules_and_cursor_survives_new_arrivals(self):
        from msgx import prefs
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(Store(Path(tmp) / "history.db")) as db:
            db.conn.executemany("INSERT INTO messages(group_id,msg_id,sender_id,ts,text) VALUES('g',?,'s',?,?)",
                                [(str(i), 1000 + i // 4, "旧消息重置" if i == 3 else "普通消息") for i in range(307)])
            db.conn.execute("INSERT INTO messages(group_id,msg_id,sender_id,ts,text) VALUES('other','outside','s',1000,'重置')")
            db.conn.commit()
            prefs_file = Path(tmp) / "prefs.yaml"
            prefs.update({"message_keywords": ["re:^(?!.*广告).*(?:重置|灰度)"]}, prefs_file)
            cfg = {"napcat": {"account": ""}, "watch": {"groups": []}}

            @contextlib.contextmanager
            def read_store(_cfg=None):
                reader = Store(db.db_path, readonly=True)
                try:
                    yield reader
                finally:
                    reader.close()
            ctx = SimpleNamespace(cfg=cfg, service_cfg=cfg, service_running=True, prefs_file=prefs_file, read_store=read_store)
            args = {"view": "list", "limit": 300, "group_id": "g", "sender_id": "s"}
            first = messages_api.handle(ctx, "messages.recent", args)
            self.assertEqual(len(first["items"]), 300)
            self.assertIsNotNone(first["next_cursor"])
            db.conn.execute("INSERT INTO messages(group_id,msg_id,sender_id,ts,text) VALUES('g','new','s',2000,'新消息重置')")
            db.conn.commit()
            second = messages_api.handle(ctx, "messages.recent", {**args, "before": first["next_cursor"]})
            self.assertIsNone(second["next_cursor"])
            self.assertEqual([r["id"] for r in second["items"]], list(range(7, 0, -1)))
            self.assertTrue(set(r["id"] for r in first["items"]).isdisjoint(r["id"] for r in second["items"]))
            self.assertIn(("重置", True), next(r for r in second["items"] if r["id"] == 4)["keyword_excerpt"])
            fields = ["🧪" + "旧" * 450 + "重置，随后又重置", "广告也写重置", "OCR 检出灰度"]
            parts = messages_api.handle(ctx, "messages.detail-marks", {"fields": fields})
            self.assertEqual([[s for s, hit in field if hit] for field in parts], [["重置", "重置"], [], ["灰度"]])
            self.assertEqual("".join(s for s, _ in parts[0]), fields[0])

    def test_highlights_use_each_images_own_text(self):
        from msgx.message_keywords import compile_rules
        rules = compile_rules(["re:^(?!.*广告).*(?:重置|)"])
        row = {"id": 7, "text": "[图片]", "images": [
            {"id": 11, "ocr_text": "广告提到重置"}, {"id": 12, "ocr_text": "🧪 测试后重置了设备"}]}
        messages_api._decorate([row], rules)
        self.assertIsNone(row["images"][0]["keyword_excerpt"])
        self.assertIn(("重置", True), row["images"][1]["keyword_excerpt"])
        messages_api._decorate([row], rules, keyword_page=True)
        self.assertEqual(row["keyword_image_id"], 12)

    def test_first_page_and_combined_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "fixture.db")
            try:
                args = [(str(i % 2), str(i), str(i % 3), "同名", i) for i in range(360)]
                store.conn.executemany("INSERT INTO messages(group_id,msg_id,sender_id,sender_name,ts) VALUES(?,?,?,?,?)", args)
                store.conn.commit()
                cfg = {"napcat": {"account": "99"}, "watch": {"groups": []}}
                ctx = SimpleNamespace(cfg=cfg, service_cfg=cfg, service_running=True,
                                      prefs_file=Path(tmp) / "prefs.yaml", read_store=lambda cfg: contextlib.nullcontext(store))
                with patch.object(store, "group_activity", side_effect=AssertionError("首屏不能读取月榜")):
                    data = messages_api.handle(ctx, "messages.recent", {"view": "list", "limit": 5, "group_id": "1", "sender_id": "2"})
                self.assertEqual([r["ts"] for r in data["items"]], [359, 353, 347, 341, 335])
                self.assertTrue(all(r["sender_id"] == "2" and r["group_id"] == "1" for r in data["items"]))
                self.assertEqual(data["related"], [])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
