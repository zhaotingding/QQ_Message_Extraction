"""真实临时 SQLite、隔离协议替身，覆盖主题取材、手动确认、修订和请求恢复。"""
import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from msgx import api_settings, config, onebot
from msgx.llm import AmbiguousResponseError, LLM
from msgx.store import Store
from msgx.time_rules import BEIJING
from msgx.topic_reports import DEFAULT_TOPIC_PROMPT, TOPIC_FORMAT, TopicReports, apply_changes, candidates
from msgx.summarize import estimate_tokens
from msgx.topic_layout import export_topic, topic_html


def response(ident, text):
    return json.dumps({"changes":[{"id":ident, "title":"检索评估", "body":text}]}, ensure_ascii=False)


class Offline:
    available = True

    def __init__(self):
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.calls = []
        self.reply = response(None, "召回率提高。")

    def snapshot(self):
        return self

    def budget_ok(self):
        return True

    async def chat(self, system, body, **options):
        self.calls.append((system, json.loads(body), options))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class TopicTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "topics.db")
        self.addCleanup(self.store.close)
        self.llm = Offline()
        self.topics = TopicReports(self.store, self.llm)
        self.addAsyncCleanup(self.topics.close)
        self.today = datetime.now(BEIJING).date()

    def report(self, ago, text, kind="daily"):
        start = datetime.combine(self.today - timedelta(days=ago), time.min, BEIJING).timestamp()
        return self.store.add_summary("", int(start), int(start)+86400, 1, text, kind)

    async def update(self, name="RAG", **options):
        value = self.topics.request(name, confirmed=True, **options)
        if value["state"] == "running":
            await self.topics.tasks["rag"]
        return value

    async def test_incremental_sources_highlights_and_late_revisions(self):
        self.report(30, "**RAG**\n老方法用于对照。")
        self.report(3, "**检索增强生成**\n甲群实测。\n\n**绘图**\n不相关。")
        self.report(1, "**RAG**\n乙群复验。")
        self.report(2, "扫码进群 HotAd HotAd HotAd\nhello friend welcome back hello")
        self.report(4, "RAG 周报不作来源", "weekly")
        topics = candidates(self.store)
        self.assertIn({"name":"RAG","days":2,"mentions":2}, topics)
        self.assertLessEqual(len(topics), 4)
        self.assertFalse({"hello", "friend", "HotAd"} & {r["name"] for r in topics})
        with self.assertRaises(ValueError):
            self.topics.request("RAG", confirmed=False)
        await self.update("检索增强生成")
        initial = self.store.topic_work("rag")
        self.assertEqual(initial["revision"], 1)
        self.assertEqual(initial["sections"][0]["parts"], [["召回率提高。", True]])
        material = str(self.llm.calls[0][1]["daily_material"])
        for yes in ("老方法","甲群","乙群"):
            self.assertIn(yes, material)
        for no in ("周报", "绘图", "HotAd"):
            self.assertNotIn(no, material)
        self.assertEqual(self.llm.calls[0][2]["purpose"], "主题报")
        self.assertEqual((await self.update())["state"], "ready")
        self.assertEqual(len(self.llm.calls), 1)
        self.report(8, "RAG 延迟补生成。")
        self.report(3, "检索增强生成 修订后方法。")
        self.llm.reply = response(1, "召回率提高。推理延迟下降。")
        self.topics.request("RAG", confirmed=True)
        await self.update("rag")  # 重复点击时取回同一个进行中的任务。
        edited = self.store.topic_work("rag")
        self.assertEqual(len(self.llm.calls), 2)
        self.assertEqual(self.llm.calls[1][1]["previous_sections"][0]["body"], "召回率提高。")
        self.assertEqual(len(self.llm.calls[1][1]["daily_material"]), 2)
        self.assertEqual(edited["revision"], 2)
        self.assertEqual(edited["sections"][0]["parts"], [["召回率提高。", False], ["推理延迟下降。", True]])

    async def test_manual_retry_preserves_previous_and_handles_empty_delta(self):
        self.report(3, "RAG 原稿")
        await self.update()
        previous = self.store.topic_reports()[0]["sections"]
        self.report(1, "RAG 追加材料。")
        self.llm.reply = AmbiguousResponseError("提交结果未知")
        await self.update()
        self.assertEqual(self.store.topic_reports()[0]["sections"], previous)
        self.assertEqual((await self.update())["state"], "confirm_retry")
        self.assertEqual(len(self.llm.calls), 2)
        self.llm.reply = '{"changes":[{"id":88,"title":"坏编号","body":"错误"}]}'
        await self.update(repeat=True)
        self.assertEqual(self.store.topic_work("rag")["state"], "invalid")
        self.llm.reply = '{"changes":[]}'
        await self.update(repeat=True)
        self.assertEqual(self.store.topic_work("rag")["revision"], 1)
        self.assertEqual((await self.update())["state"], "ready")
        self.assertEqual(len(self.llm.calls), 4)

    def test_new_section_with_same_heading_keeps_earlier_findings(self):
        previous = [{"id":1,"title":"检索评估","body":"第一组测试。第二组测试。"}]
        result = apply_changes(previous, response(None, "第二组测试。第三组测试。"))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["body"], "第一组测试。第二组测试。\n第三组测试。")

    async def test_custom_terms_rebuild_then_increment_preserves_visual_and_marks_only_delta(self):
        self.report(4, "Ollama 原机器实测 20 ms。")
        self.report(2, "vLLM 在相同条件实测 10 ms。")
        self.report(1, "完全无关的私聊。")
        name = "端侧延迟"
        bar = {"kind":"table", "caption":"同设备延迟","headers":["方案","延迟"],
               "rows":[["甲","20 ms"],["乙","10 ms"]],"bar_column":2}
        self.llm.reply = json.dumps({"overview":"两种实现完成对照。","changes":[{"id":None,"title":"设备实测","body":"已有结论。","visual":bar}]})
        self.topics.request(name, confirmed=True, keywords="Ollama，vLLM、ollama")
        await self.topics.tasks[name]
        old = self.store.topic_work(name)
        self.assertEqual(old["keywords"], ["Ollama","vLLM"])
        self.assertEqual(len(old["sources"]), 2)
        self.assertNotIn("私聊", json.dumps(self.llm.calls[0][1], ensure_ascii=False))
        self.assertEqual(self.topics.request(name, confirmed=True)["note"], "没有新的相关日报")
        self.llm.reply = json.dumps({"overview":"按延迟比较。","changes":[{"id":None,"title":"延迟","body":"重编结论。","visual":bar}]})
        self.topics.request(name, confirmed=True, rebuild=True)
        self.assertEqual(self.store.topic_work(name)["sections"],old["sections"])
        await self.topics.tasks[name]
        baseline=self.store.topic_work(name)
        self.assertEqual(baseline["revision"],2)
        html=topic_html(self.store,baseline,None)
        self.assertIn('<table>',html)
        self.assertIn('width:50.00%',html)
        self.assertNotIn('<span class="revision-new">',html)
        self.report(3, "Ollama 新进展。")
        self.llm.reply = response(1,"重编结论。新进展。")
        self.topics.request(name, confirmed=True)
        await self.topics.tasks[name]
        final=self.store.topic_work(name)
        self.assertEqual(len(self.llm.calls[-1][1]["daily_material"]),1)
        self.assertEqual(self.llm.calls[-1][1]["previous_sections"][0]["visual"],bar)
        self.assertEqual(final["revision"],3)
        page=export_topic(self.store,final,self.store.db_path.parent,None).read_text(encoding="utf8")
        self.assertIn('重编结论。<span class="revision-new">新进展。</span>',page)
        self.assertIn('<table>',page)
        self.assertEqual(self.topics.request(name,confirmed=True)["state"],"ready")
        self.assertEqual(len(self.llm.calls),3)
        self.report(1, "Ollama 复测修正一项数值。")
        revised = {**bar, "rows":[["乙","10 ms"],["甲","18 ms"]]}
        self.llm.reply = json.dumps({"changes":[{"id":1,"title":"延迟","body":"重编结论。新进展。","visual":revised}]})
        self.topics.request(name, confirmed=True)
        await self.topics.tasks[name]
        record = self.store.topic_work(name)
        self.assertEqual(record["sections"][0]["visual_marks"]["cells"], [[1,1]])
        self.assertIn('<span class="revision-new">18 ms</span>',topic_html(self.store,record,None))
        self.assertNotIn('<span class="revision-new">10 ms</span>',topic_html(self.store,record,None))

    async def test_topic_table_and_picture_are_persisted_and_revised_independently(self):
        self.report(4, "RAG 的本地测试已完成。")
        pic = {"kind":"illustration","mode":"process","caption":"读入再验证",
               "items":[{"icon":"files","label":"加载文档"},{"icon":"test","label":"核对结果"}]}
        bar = {"kind":"table","caption":"同设备延迟","headers":["方案","延迟"],
               "rows":[["A","18 ms"],["B","12 ms"]],"bar_column":2}
        self.llm.reply = json.dumps({"changes":[{"id":None,"title":"本地文档完成复验","body":"两种方案都已通过。",
                                                "visual":bar,"picture":pic}]})
        await self.update()
        original = self.store.topic_work("rag")
        page = topic_html(self.store, original, None)
        self.assertIn('class="report-illustration"', page)
        self.assertIn('class="bar-track"', page)
        self.assertIn('href="#story-1"', page)
        self.assertNotIn('<div class="updated-visual"', page)
        self.report(3, "RAG 的验收方法改为逐项核对。")
        pic["items"][1]["label"] = "逐项核对"
        self.llm.reply = json.dumps({"changes":[{"id":1,"title":"本地文档完成复验","body":"两种方案都已通过。","picture":pic}]})
        await self.update()
        edited = self.store.topic_work("rag")
        self.assertEqual(edited["revision"], 2)
        section = edited["sections"][0]
        self.assertEqual(section["visual"], original["sections"][0]["visual"])
        self.assertFalse(section["visual_new"])
        self.assertTrue(section["picture_new"])
        self.assertFalse(any(added for _,added in section["parts"]))
        self.assertIn('<div class="updated-visual"', topic_html(self.store, edited, None))
        self.assertIn("picture", self.llm.calls[-1][1]["previous_sections"][0])
        kept = apply_changes(edited["sections"], {"changes":[{"id":1, "title":"复验结束","body":"补记结果。"}]})
        self.assertEqual(kept[0]["picture"], pic)
        deltas = {"changes":[{"id":1,"title":"复验结束","body":"补记结果。","picture":None}]}
        self.assertNotIn("picture", apply_changes(kept,deltas)[0])
        with self.assertRaises(ValueError):
            apply_changes(kept, {"changes":[{"id":1,"title":"复验结束","body":"补记结果。",
                                             "picture":{"kind":"image","caption":"跨期图片","image_id":999}}]})

    async def test_authenticated_route_and_multiple_batches(self):
        for i in range(1, 5):
            self.report(i, "RAG 资料 " + "测"*450)
        app = web.Application()
        app["cfg"] = {"onebot": {"access_token": "isolated"}}
        app["pipe"] = SimpleNamespace(topics=self.topics)
        app.router.add_post("/topics/update", onebot._topic_update)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        payload = {"name": "自选技术线索", "keywords": ["RAG","召回"], "confirmed": True}
        self.assertEqual((await client.post("/topics/update",json=payload)).status, 403)
        headers = {"Authorization":"Bearer isolated"}
        # 预算留给当期格式和一份日报，同时确保 4 份材料不能一次送完。
        capacity = estimate_tokens(DEFAULT_TOPIC_PROMPT + "\n\n" + TOPIC_FORMAT) + 1050
        with patch("msgx.topic_reports.period_token_limits", return_value=(2000, capacity)):
            result = await client.post("/topics/update",json=payload,headers=headers)
            self.assertEqual(result.status, 200)
            task = self.topics.tasks.get("自选技术线索")
            if task:
                await task
        record = self.store.topic_work("自选技术线索")
        self.assertGreater(len(self.llm.calls), 1, record["note"])
        self.assertEqual(sum(len(body["daily_material"]) for _,body,_ in self.llm.calls), 4)
        self.assertEqual(len(record["sources"]), 4)
        self.assertEqual(record["keywords"], ["RAG","召回"])

    async def test_invalid_rebuild_keeps_published_scope_and_requires_confirmed_retry(self):
        self.report(2, "RAG 与向量检索完成了复测。")
        await self.update()
        original = self.store.topic_work("rag")
        self.llm.reply = json.dumps({"changes":[{"id":None,"title":"修订","body":"新结论。",
                                                 "visual":{"kind":"table","headers":["甲","乙"],"rows":[["缺一列"]]}}]})
        await self.update(rebuild=True, keywords=["向量检索"])
        failed = self.store.topic_work("rag")
        self.assertEqual(failed["state"], "invalid")
        self.assertEqual(failed["sections"], original["sections"])
        self.assertEqual((failed["keywords"],failed["revision"]), (["RAG"],1))
        self.assertEqual(self.store.topic_reports(with_sections=False)[0]["work_keywords"], ["向量检索"])
        with self.assertRaises(ValueError):
            self.store.save_topic_keywords("rag","RAG",["别的关键词"],1)
        self.assertEqual((await self.update())["state"], "confirm_retry")
        self.assertEqual(len(self.llm.calls),2)
        self.llm.reply = response(None,"重编已完成。")
        await self.update(repeat=True)
        finished = self.store.topic_work("rag")
        self.assertEqual((finished["revision"],finished["keywords"],finished["state"]),(2,["向量检索"],"ready"))
        self.assertTrue(finished["baseline"])

    async def test_official_retrieval_reuses_request_and_accounts_once(self):
        class Stub(LLM):
            posts = reads = 0
            def snapshot(self):
                return self
            def resume_snapshot(self, metadata):
                return self
            async def _post(self, payload):
                self.posts += 1
                return {"response_id":"resp_local","response_status":"queued"}
            async def _retrieve_response(self, _):
                self.reads += 1
                if self.reads == 1:
                    raise RuntimeError("隔离断线")
                return {"response_id":"resp_local","response_status":"completed","service_tier":"default",
                        "choices":[{"finish_reason":"stop","message":{"content":response(None, "隔离结果。")}}],
                        "usage":{"prompt_tokens":100,"completion_tokens":30}}
        self.report(1, "RAG 一条新进展")
        cfg = api_settings.apply(config.DEFAULTS, {**api_settings.DEFAULTS, "provider":"测试"})
        llm = Stub(cfg, self.store)
        llm.configure("offline-not-a-key")
        self.topics.llm = llm
        await self.update()
        self.assertEqual(self.store.topic_work("rag")["state"], "interrupted")
        await self.update()
        self.assertEqual((llm.posts,llm.reads), (1,2))
        self.assertEqual(self.store.topic_reports()[0]["revision"], 1)
        charges = self.store.conn.execute("SELECT source_type FROM api_calls WHERE purpose='主题报'").fetchall()
        self.assertEqual([r["source_type"] for r in charges], ["汇总报告"])


if __name__ == "__main__":
    unittest.main()
