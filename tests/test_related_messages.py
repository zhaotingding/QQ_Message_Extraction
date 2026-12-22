"""与我相关：协议、历史迁移、跨群与多账号，仅合成数据。"""
import json
import copy
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx.models import parse_onebot_event, message_links
from msgx.store import Store
from msgx.onebot import _messages_recent
from msgx.config import DEFAULTS
from msgx.pipeline import Pipeline

class RelatedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "related.db", filters={"blocked_senders": []})
        self.addCleanup(self.store.close)
        self.seq = 0

    def add(self, sender="200", group="1", segments=None, receiver="100", ident=None):
        self.seq += 1
        event = {"post_type": "message_sent" if sender == receiver else "message", "message_type": "group",
                 "message_id": ident or str(self.seq), "group_id": group, "user_id": sender,
                 "self_id": receiver, "time": 1000+self.seq,
                 "message": segments if segments is not None else [{"type": "text", "data": {"text": "正文"}}]}
        msg = parse_onebot_event(event, receiver)
        return self.store.insert_message(msg, bot_uin=receiver)

    async def test_own_mentions_and_quotes_exclude_all_and_do_not_confuse_accounts(self):
        own = self.add(sender="100", ident="original")
        at = self.add(segments="[CQ:at,qq=100]回答")
        reply = self.add(segments="[CQ:reply,id=original]引用回答")
        cross_account = self.add(receiver="999", segments="[CQ:at,qq=100]单独回复")
        self.add(segments="[CQ:at,qq=all][CQ:at,qq=100]广播")
        self.add(segments="[CQ:at,qq=999]别人的消息")
        self.add(group="2", segments="[CQ:reply,id=original]不同群同ID不能关联")
        self.add(segments="[CQ:reply,id=missing]原文缺失")
        self.add(segments="提到@全体成员这个词不是真正的群提醒")
        rows = self.store.recent_messages(200, account="100", related_only=True)
        self.assertEqual({r["id"] for r in rows}, {own, at, reply, cross_account})
        self.assertEqual({r["id"]: r["relation"] for r in rows}[own], "self")
        self.assertEqual(self.store.recent_messages(account="", related_only=True), [])
        self.assertNotIn(own, {r["id"] for r in self.store.recent_messages(account="999", related_only=True)})
        for _ in range(20):
            self.add()
        self.assertEqual(len(self.store.recent_messages(2, account="100", related_only=True)), 2)
        self.assertTrue(all(not r["relation"] for r in self.store.recent_messages(2, account="100")))
        pipe = SimpleNamespace(store=self.store, target_account="100", bot_uin="999")
        result = json.loads((await _messages_recent(SimpleNamespace(query={"limit": "2", "images": "1", "group_id": "1"}, app={"pipe": pipe}))).text)
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["related"]), 2)
        self.assertEqual(result["related_account"], "100")

    def test_list_protocol_and_message_ids(self):
        targets, reply = message_links({"message": [{"type":"at","data":{"qq":100}},
            {"type":"at","data":{"qq":"all"}}, {"type":"reply","data":{"id":12}}]})
        self.assertEqual((targets, reply), (["100"], "12"))

    async def test_short_personal_messages_survive_length_filter_but_stay_out_of_reports(self):
        cfg = copy.deepcopy(DEFAULTS)
        root = Path(self.temp.name)
        cfg["app"].update(db_path=str(root / "ingest.db"), media_dir=str(root / "media"),
                          report_dir=str(root / "reports"))
        cfg["filters"].update(min_text_length=9, skip_image_only=True, skip_face_only=True,
                              skip_record=True, blocked_senders=["已屏蔽"])
        cfg["napcat"]["account"] = "100"
        cfg["watch"]["groups"] = ["1", "2"]
        with patch("msgx.pipeline.api_key", return_value=""):
            pipe = Pipeline(cfg)
        self.addAsyncCleanup(pipe.stop)

        async def send(mid, message, sender=200, group=1, account=100, name="群友"):
            return await pipe.handle_event({
                "post_type": "message_sent" if sender == account else "message", "message_type": "group",
                "self_id": account, "user_id": sender, "group_id": group, "message_id": mid,
                "time": 1000 + mid, "sender": {"nickname": name}, "message": message,
            })

        # 复现对一张已按类型过滤的本人图片同时引用和点名。两条关系只对应一条消息。
        original = await send(1, [{"type": "image", "data": {"url": "fixture:original"}}], sender=100)
        self.assertTrue(original["filtered"])
        reply = [{"type": "reply", "data": {"id": 1}}, {"type": "at", "data": {"qq": "100"}},
                 {"type": "text", "data": {"text": "  这是啥软件"}}]
        incoming = await send(2, reply)
        self.assertTrue(incoming["ok"], incoming)
        self.assertTrue((await send(2, reply))["duplicate"])
        self.assertEqual(pipe.store.get_message(incoming["row_id"])["text"], "这是啥软件")
        for mid, contents, sender in (
            (3, "是的", 100), (4, "[CQ:reply,id=3]收到", 200), (5, "[CQ:at,qq=100]好的", 201),
            (6, [reply[1]], 201), (7, "[CQ:at,qq=100]", 202), (8, "[CQ:reply,id=1]", 202),
        ):
            with self.subTest(mid=mid):
                result = await send(mid, contents, sender)
                self.assertTrue(result["ok"], result)
                self.assertTrue(pipe.store.get_message(result["row_id"])["text"].strip())
        self.assertEqual(pipe.store.count_messages_window(1000, 1100), 0)
        self.assertEqual(pipe.store.messages_between_all(999, 1099), [])
        for mid, contents, options in (
            (9, "好的", {}), (10, "[CQ:at,qq=999]收到", {}), (11, "[CQ:reply,id=1]收到", {"group": 2}),
            (12, "[CQ:reply,id=999]好的", {}), (13, "[CQ:at,qq=all][CQ:at,qq=100]通知", {}),
            (14, reply, {"name": "已屏蔽"}), (15, reply, {"account": 999}), (16, reply, {"group": 99}),
            (17, "@100 好的", {}), (18, "[CQ:reply,id=2]你好", {}), (19, "[CQ:at,qq=100][CQ:record,file=test]", {}),
        ):
            with self.subTest(mid=mid):
                self.assertFalse((await send(mid, contents, **options))["ok"])
        self.assertEqual(pipe.store.group_message_count("1"), 8)
        rows = pipe.store.recent_messages(account="100", related_only=True)
        self.assertEqual([r["relation"] for r in rows], ["reply"] * 5 + ["self", "reply", "self"])
        self.assertTrue((await send(20, "[CQ:at,qq=100]123456789"))["ok"])
        mixed = await send(21, [reply[1], {"type": "text", "data": {"text": "看图"}},
                                {"type": "image", "data": {"url": "fixture:short"}}])
        self.assertTrue(mixed["filtered"])
        image = pipe.store.recent_messages(1, account="100", relation="reply")[0]["images"][0]
        self.assertEqual(image["message_row"], mixed["row_id"])
        pipe.store.set_image_result(image["id"], media_path="fixture.png", media_state="done", ocr_text="测试图")
        self.assertEqual(pipe.store.get_image(image["id"])["screen_state"], "blocked")
        self.assertEqual(pipe.store.screening_images(), [])
        context = pipe.store.image_context(original["row_id"], after_seconds=900)
        self.assertIn("123456789", context)
        self.assertNotIn("这是啥软件", context)
        self.assertNotIn("看图", context)
        self.assertEqual(pipe.store.count_messages_window(1000, 1100), 1)
        activity = pipe.store.group_activity(now=datetime.fromtimestamp(1021, timezone.utc), account="100")
        self.assertEqual(sum(group["count"] for group in activity["groups"]), 1)
        self.assertEqual(pipe.store.conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0], 0)
        pipe.cfg["filters"]["min_text_length"] = 0
        self.assertTrue((await send(22, "[CQ:at,qq=100]"))["filtered"])
        self.assertFalse((await send(23, "[CQ:at,qq=999]"))["ok"])
        self.assertFalse((await send(24, ""))["ok"])
        self.assertTrue((await send(25, "[CQ:at,qq=999]", sender=100))["filtered"])
        self.assertFalse((await send(26, [{"type": "reply", "data": {"id": None}}], sender=100))["ok"])

    async def test_relation_filter_combines_with_group_sender_and_limit(self):
        own = self.add(sender="100", ident="original")
        answer = self.add(sender="200", segments="[CQ:reply,id=original][CQ:at,qq=100]引用")
        mention = self.add(sender="201", segments="[CQ:at,qq=100]问我")
        self.add(sender="200", group="2", segments="[CQ:at,qq=100]其它群")
        for _ in range(6):
            self.add(sender="100")
        self.add(sender="100", segments="[CQ:at,qq=all]通知")
        self.add(sender="200", segments="[CQ:at,qq=all][CQ:at,qq=100]通知")
        args = dict(account="100", related_only=True, group_id="1", limit=2)
        result = self.store.recent_messages(**args, relation="reply")
        self.assertEqual([r["id"] for r in result], [mention, answer])
        self.assertEqual([r["id"] for r in self.store.recent_messages(**args, relation="reply", sender_id="200")], [answer])
        self.assertEqual(self.store.recent_messages(**args, relation="self", sender_id="200"), [])
        self.assertTrue(all(r["relation"] == "self" for r in self.store.recent_messages(**args, relation="self")))
        self.assertEqual(self.store.recent_messages(**args, relation="all"), self.store.recent_messages(**args))
        self.assertEqual(self.store.recent_messages(1, account="", related_only=True, relation="reply"), [])
        with self.assertRaises(ValueError):
            self.store.recent_messages(**args, relation="other")
        self.assertEqual(self.store.recent_messages(**args, relation="self", offset=6)[0]["id"], own)

    def test_sparse_related_messages_in_large_group_have_bounded_query_work(self):
        own = self.add(sender="100", ident="original")
        reply = self.add(segments="[CQ:reply,id=original]引用回答")
        # 大群历史远多于相关消息；不存在的引用必须按消息 ID 查找，不能扫描整段群历史。
        self.store.conn.executemany(
            "INSERT INTO messages(group_id,msg_id,sender_id,ts,reply_to) VALUES('1',?,'200',?,?)",
            ((f"bulk-{i}", 2000+i, "missing" if i % 10 == 0 else "") for i in range(135000)))
        self.store.conn.commit()
        steps = 0
        def budget():
            nonlocal steps
            steps += 10000
            return steps > 1000000
        self.store.conn.set_progress_handler(budget, 10000)
        try:
            rows = self.store.recent_messages(200, account="100", related_only=True)
            self.assertEqual([r["id"] for r in rows], [reply, own])
            self.assertEqual([r["id"] for r in self.store.recent_messages(account="100", relation="reply")], [reply])
        finally:
            self.store.conn.set_progress_handler(None, 0)

    async def test_own_sent_event_and_quote_enter_pipeline_without_llm(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = copy.deepcopy(DEFAULTS)
            cfg["app"].update(db_path=str(Path(directory)/"test.db"),
                              media_dir=str(Path(directory)/"media"), report_dir=str(Path(directory)/"reports"))
            pipe = Pipeline(cfg)
            pipe.llm._post = AsyncMock(side_effect=AssertionError("不得调用模型"))
            try:
                own = {"post_type":"message_sent", "message_type":"group", "self_id":100,
                       "user_id":100, "group_id":1, "message_id":1, "time":1000, "message":"我的消息"}
                await pipe.submit(own)
                result = await pipe.handle_event(pipe.ingest_q.get_nowait())
                self.assertTrue(result.get("ok"))
                await pipe.handle_event({**own, "post_type":"message", "user_id":200,
                                         "message_id":2, "time":1001, "message":"[CQ:reply,id=1]回复"})
                self.assertEqual([r["relation"] for r in pipe.store.recent_messages(account="100", related_only=True)], ["reply", "self"])
                pipe.llm._post.assert_not_awaited()
            finally:
                await pipe.stop()

    def test_legacy_backfill_preserves_rows_and_only_known_relations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"old.db"
            old = Store(path)
            event = {"post_type":"message", "message_type":"group", "group_id":"1", "message_id":"old",
                     "user_id":"200", "time":1, "message":"[CQ:at,qq=100]历史"}
            old.insert_message(parse_onebot_event(event, "999"), bot_uin="999")
            before = old.conn.execute("SELECT id,text FROM messages").fetchall()
            old.conn.execute("DROP INDEX idx_msg_links")
            old.conn.execute("ALTER TABLE messages DROP COLUMN mentioned_ids")
            old.conn.commit()
            old.close()
            migrated = Store(path)
            self.assertEqual([tuple(r) for r in before], [tuple(r) for r in migrated.conn.execute("SELECT id,text FROM messages")])
            self.assertEqual(len(migrated.recent_messages(account="100", related_only=True)), 1)
            migrated.close()
            again = Store(path)
            self.assertEqual(len(again.recent_messages(account="100", related_only=True)), 1)
            again.close()

if __name__ == "__main__":
    unittest.main()
