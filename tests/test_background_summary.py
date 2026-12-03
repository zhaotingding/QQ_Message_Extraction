"""模拟 OpenAI 后台任务及断线，验证恢复、成稿和只记账一次；不调用付费 API。"""
import asyncio
import copy
import json
import sys
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import ClientPayloadError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx import api_settings
from msgx.config import DEFAULTS
from msgx.llm import LLM, BackgroundResponsePending, AmbiguousResponseError, IncompleteResponse, APIRequestRejected
from msgx.pipeline import Pipeline
from msgx.store import Store
from msgx.summarize import Summarizer


def response(status, text="完整摘要", identity="resp_test"):
    data = dict(id=identity, status=status, service_tier="flex", output=[], usage=None)
    if status == "completed":
        data.update(output=[dict(type="message", content=[dict(type="output_text", text=text)])],
                    usage=dict(input_tokens=100, output_tokens=10, input_tokens_details=dict(cached_tokens=20)))
    return SimpleNamespace(status=200, headers={"Content-Type": "application/json", "x-request-id": "req_original"},
                           text=AsyncMock(return_value=json.dumps(data)))


class BackgroundSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = Store(self.folder / "messages.db")
        self.addCleanup(lambda: self.store.close())
        self.cfg = api_settings.apply(copy.deepcopy(DEFAULTS), api_settings.DEFAULTS)
        self.cfg["llm"]["credential_store"] = False
        self.cfg["app"]["report_dir"] = str(self.folder / "reports")
        self.cfg["summary"]["target_chars"] = 3000
        self.llm = LLM(self.cfg, self.store)
        self.llm.configure("synthetic-key")
        self.llm.snapshot = lambda: self.llm
        self.posts, self.gets = [], []
        self.fail_get = True
        self.response_text = "完整摘要"

        @asynccontextmanager
        async def post(url, **options):
            self.posts.append((url, json.loads(options["data"])))
            yield response("queued")

        @asynccontextmanager
        async def get(url, **options):
            self.gets.append(url)
            if self.fail_get:
                raise ClientPayloadError("模拟正文断线")
            yield response("completed", self.response_text)

        self.llm.session = AsyncMock(return_value=SimpleNamespace(post=post, get=get))
        self.key = ("daily", "2026-10-08", "2026-10-09")
        start, end = Pipeline._period_bounds(date(2026, 10, 8), date(2026, 10, 9))
        self.store.conn.execute("INSERT INTO messages(group_id,msg_id,ts,text) VALUES('g','1',?,'有效消息')", (start + 100,))
        self.store.conn.commit()

    async def run_daily(self):
        return await Summarizer(self.llm.cfg, self.store, self.llm).run_period(
            "daily", date(2026, 10, 8), date(2026, 10, 9))

    async def test_missing_accepted_response_only_replaced_after_separate_confirmation(self):
        @asynccontextmanager
        async def post(url, **options):
            self.posts.append(json.loads(options["data"]))
            yield response("queued", identity=f"resp_sample_{len(self.posts)}")

        @asynccontextmanager
        async def get(url, **options):
            self.gets.append(url)
            if url.endswith("resp_sample_1"):
                error = {"error":{"type":"invalid_request_error","message":"Response with id 'resp_sample_1' not found."}}
                yield SimpleNamespace(status=404, headers={"x-request-id":"req_lookup"}, text=AsyncMock(return_value=json.dumps(error)))
            else:
                yield response("completed", identity="resp_sample_2")

        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe.llm, pipe.cfg = self.store, self.llm, self.cfg
        pipe._stop = asyncio.Event()
        pipe.summarizer = Summarizer(self.cfg, self.store, self.llm)
        pipe._init_summary_scheduler()
        args = ("daily", date(2026,10,8), date(2026,10,9))
        client = SimpleNamespace(post=post, get=get)
        self.llm.session = AsyncMock(return_value=client)
        with patch("msgx.config.api_key", return_value="synthetic-key"), patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            self.assertFalse(await pipe._ensure_summary_period(*args, 100, {}))
            job = self.store.summary_job(*self.key)
            self.assertEqual(job["state"], "blocked")
            self.assertIn("找不到", job["error"])
            self.assertEqual(pipe.summary_schedule_status()["failures"][0]["recovery_action"], "missing")
            self.assertFalse(await pipe._ensure_summary_period(*args, 120, {}))
            pipe.retry_summary_job(*self.key, confirmed=True, revision=job["updated_at"], mode="retrieve")
            with patch.object(Summarizer, "_progress") as progress:
                self.assertFalse(await pipe._ensure_summary_period(*args, 130, {}))
            messages = [c.args[0] for c in progress.call_args_list]
            self.assertTrue(any("沿用原响应 ID" in m for m in messages))
            self.assertFalse(any("提交全部消息" in m for m in messages))
            revision = self.store.summary_job(*self.key)["updated_at"]
            self.assertEqual((len(self.posts),len(self.gets)), (1,2))
            self.assertEqual(self.store.api_usage_details()["items"], [])
            for confirmed, stamp in ((False,revision), (True,job["updated_at"])):
                with self.assertRaises(ValueError):
                    pipe.retry_summary_job(*self.key, confirmed=confirmed, revision=stamp, mode="regenerate")
            self.assertEqual(self.store.summary_request(self.key)["response_id"], "resp_sample_1")
            pipe.retry_summary_job(*self.key, confirmed=True, revision=revision, mode="regenerate")
            with self.assertRaises(ValueError):
                pipe.retry_summary_job(*self.key, confirmed=True, revision=revision, mode="regenerate")
            self.assertTrue(self.store.claim_summary_job(*self.key, 135))
            self.store.close()
            self.store = Store(self.folder / "messages.db")
            pipe.store = pipe.summarizer.store = self.llm.store = self.store
            pipe._recover_summary_jobs(136)
            self.assertEqual(self.store.summary_job(*self.key)["attempts"], 0)
            self.store.conn.execute("DELETE FROM messages")
            self.store.conn.commit()
            with patch.object(LLM, "budget_wait_reason", return_value="等待预算"):
                self.assertFalse(await pipe._ensure_summary_period(*args, 140, {}))
            self.assertEqual(len(self.posts), 1)
            with patch.object(pipe, "_due_summary_periods", return_value=[]):
                await pipe._catch_up_summaries()
            self.assertEqual(self.store.summary_job(*self.key)["state"], "done")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0]["input"], self.posts[1]["input"])
        self.assertEqual(self.gets[-1].split("/")[-1], "resp_sample_2")
        self.assertEqual(self.store.summary_job(*self.key)["attempts"], 1)
        self.assertEqual(len(self.store.api_usage_details()["items"]), 1)
        history = self.store.conn.execute("SELECT * FROM summary_request_replacements").fetchall()
        self.assertEqual([(r["response_id"],r["request_id"]) for r in history], [("resp_sample_1","req_original")])
        self.assertIsNone(self.store.replacement_snapshot(self.key))

    async def test_legacy_or_unrelated_404_cannot_authorize_a_fresh_request(self):
        metadata = {"signature":"signature", "api":{"model":"isolation"}, "active_api_profile":"test",
                    "report_info":{"prepared":{"blocks":[["材料",[1]]]}}}
        self.store.start_summary_request(self.key, metadata, 90)
        self.store.update_summary_request(self.key, response_id="resp_accepted", request_id="req_original")
        self.store.save_summary_job(*self.key, "blocked", now=100, error="HTTP 404：API 请求未成功")
        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe._summary_wake = self.store, asyncio.Event()
        for status, error in [(404, {"type":"invalid_request_error","message":"Response with id 'resp_other' not found."}),
                              (404, {"code":"model_not_found"}), (404, {}), (403, {"code":"permission_denied"}),
                              (503, {})]:
            @asynccontextmanager
            async def get(url, **options):
                yield SimpleNamespace(status=status, headers={}, text=AsyncMock(return_value=json.dumps({"error":error})))
            self.llm.session = AsyncMock(return_value=SimpleNamespace(get=get))
            with self.subTest(status=status, error=error), self.assertRaises((APIRequestRejected, BackgroundResponsePending)):
                await self.llm._background_response({}, self.key, self.store.summary_request(self.key))
            self.assertEqual(self.store.summary_jobs_in_state("blocked")[0]["recovery_action"], "retrieve")
            with self.assertRaises(ValueError):
                pipe.retry_summary_job(*self.key, confirmed=True, revision=100, mode="regenerate")
            self.assertEqual(self.store.summary_job(*self.key)["updated_at"], 100)
        self.store.mark_response_missing(self.key, "resp_other")
        self.assertFalse(self.store.summary_request(self.key)["lookup_missing"])
        self.assertEqual(self.store.conn.execute("SELECT count(*) FROM summary_request_replacements").fetchone()[0], 0)
        self.assertEqual(self.posts, [])

    async def test_sol_flex_rejected_locally_then_standard_uses_one_new_post(self):
        legacy = {**api_settings.DEFAULTS, "model": "gpt-6.2-sol", "reasoning": "max", "service_tier": "flex"}
        # 已保存的不兼容档案仍可打开编辑，不能阻断应用启动，也不能提交付费任务。
        profiles, active = api_settings.catalog({}, {"api_profiles": {"openai": legacy}})
        self.llm.cfg = api_settings.apply(self.cfg, profiles[active])
        self.llm.llm = self.llm.cfg["llm"]
        result = await self.llm._read_response(response("completed"))
        result["service_tier"] = "default"
        self.llm._retrieve_response = AsyncMock(return_value=result)
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(ValueError, "gpt-6.2-sol.*Flex"):
                await self.run_daily()
            self.assertEqual(self.posts, [])
            self.assertIsNone(self.store.summary_request(self.key))
            self.assertEqual(self.store.api_usage_details()["items"], [])
            self.llm.cfg["api"]["service_tier"] = "default"
            report = await self.run_daily()
        self.assertEqual(report["content"], "完整摘要")
        self.assertEqual([body["service_tier"] for _, body in self.posts], ["default"])
        self.assertEqual(self.posts[0][1]["reasoning"], {"effort": "max"})
        self.assertEqual(self.store.api_usage_details()["items"][0]["service_tier"], "default")

    def test_model_tier_validation_only_applies_to_known_official_models(self):
        for model in ("gpt-6.2-sol", "gpt-6.2-astra"):
            values = {**api_settings.DEFAULTS, "model": model, "reasoning": "high"}
            with self.subTest(model=model), self.assertRaisesRegex(ValueError, "Flex"):
                api_settings.validate(values)
            self.assertEqual(api_settings.validate({**values, "base_url": "https://gateway.invalid"})["model"], model)
        self.assertEqual(api_settings.validate(api_settings.DEFAULTS)["service_tier"], "flex")

    async def test_confirmed_retry_keeps_terra_reasoning_and_reserves_output(self):
        self.cfg["api"].update(model="gpt-6.1-terra", reasoning="max", max_output_tokens=11776)
        self.llm.llm["model"] = "gpt-6.1-terra"
        self.cfg["summary"]["target_chars"] = 3500
        # 模拟已计账的截断结果。确认补生成应发一次新请求，旧任务不再查询或记账。
        failed = response("incomplete", identity="resp_exhausted")
        body = json.loads(await failed.text())
        body["usage"] = {"input_tokens": 330392, "output_tokens": 11776}
        failed.text = AsyncMock(return_value=json.dumps(body))
        self.llm._retrieve_response = AsyncMock(return_value=await self.llm._read_response(failed))
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(IncompleteResponse):
                await self.run_daily()
        self.assertEqual(self.posts[0][1]["max_output_tokens"], 11776)
        self.assertEqual(self.posts[0][1]["reasoning"], {"effort": "max"})
        self.store.save_summary_job(*self.key, "blocked", now=101, attempts=1)
        pipe = Pipeline.__new__(Pipeline)
        pipe.store = self.store
        pipe._summary_wake = asyncio.Event()
        pipe.retry_summary_job(*self.key, confirmed=True, revision=101)
        self.cfg["api"]["max_output_tokens"] = 128000
        self.llm._retrieve_response.return_value = await self.llm._read_response(response("completed"))
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            result = await self.run_daily()
        self.assertEqual(len(self.posts), 2)
        payload = self.posts[-1][1]
        self.assertEqual(payload["reasoning"], {"effort": "max"})
        self.assertEqual(payload["max_output_tokens"], 36776)
        self.assertEqual(payload["service_tier"], "flex")
        self.assertEqual(self.cfg["api"]["reasoning"], "max")
        self.assertEqual(result["content"], "完整摘要")
        self.assertEqual(len(self.store.api_usage_details()["items"]), 2)

    async def test_disconnect_restart_preserves_material_profile_and_single_bill(self):
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(BackgroundResponsePending):
                await self.run_daily()
        payload = self.posts[0][1]
        self.assertTrue(self.posts[0][0].endswith("/responses"))
        self.assertTrue(payload["background"])
        self.assertTrue(payload["store"])
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["service_tier"], "flex")
        self.assertEqual(self.store.summary_request(self.key)["response_id"], "resp_test")
        self.assertNotIn("synthetic-key", json.dumps(self.store.summary_request(self.key)))
        self.assertEqual(self.store.api_usage_details()["items"], [])
        self.store.close()
        self.store = Store(self.folder / "messages.db")
        self.llm.store = self.store
        self.store.conn.execute("DELETE FROM messages")
        self.store.conn.commit()
        self.llm.cfg["api"]["input_price"] = 999
        self.llm.cfg["summary"]["target_chars"] = 9000
        self.fail_get = False
        self.response_text = "<article><h1>测试日报</h1><section><h2>离线部署</h2><p>已运行。</p></section></article>"
        # 模拟成稿保存失败：API 结果及账单已经持久保存，下一次只完成本地写入。
        with patch("msgx.config.api_key", return_value="synthetic-key"), \
                patch.object(LLM, "budget_wait_reason", side_effect=AssertionError("取回已接受的摘要不检查新请求预算")):
            with patch.object(Summarizer, "_write_report", side_effect=OSError("模拟文件写入失败")):
                with self.assertRaises(OSError):
                    await self.run_daily()
            result = await self.run_daily()
        self.assertIn('<section class="story"', Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(result["content"], "# 测试日报\n\n## 离线部署\n\n已运行。")
        self.assertEqual(result["count"], 1)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(len(self.gets), 2)
        ledger = self.store.api_usage_details()["items"]
        self.assertEqual(len(ledger), 1)
        self.assertAlmostEqual(ledger[0]["cost_cny"], (80*.1+20*.01+10*.5)/1_000_000*7*.5)
        self.assertEqual(ledger[0]["request_id"], "req_original")

    async def test_first_poll_window_is_waiting_for_the_accepted_request(self):
        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe.llm, pipe.cfg = self.store, self.llm, self.cfg
        pipe._stop = asyncio.Event()
        pipe.summarizer = Summarizer(self.cfg, self.store, self.llm)
        pipe._init_summary_scheduler()
        args = ("daily", date(2026,10,8), date(2026,10,9))
        accepted = await self.llm._read_response(response("in_progress"))
        self.llm._post = AsyncMock(return_value=accepted)
        with patch("msgx.llm.time", wraps=time) as clock, self.assertLogs("msgx.summary_scheduler", level="INFO") as logs:
            clock.monotonic.side_effect = [0, 901]
            self.assertFalse(await pipe._ensure_summary_period(*args, 100, {}))
        self.assertTrue(all(entry.levelname == "INFO" for entry in logs.records), logs.output)
        self.assertIn("下次查询", "".join(logs.output))
        self.assertNotIn("失败", "".join(logs.output))
        status = pipe.summary_schedule_status()
        self.assertTrue(status["awaiting_response"])
        self.assertIn("预计下次查询", status["message"])
        row = next(job for job in status["failures"] if job["start_date"] == self.key[1])
        self.assertEqual((row["state"],row["recovery_action"],row["attempts"]), ("retry","retrieve",1))
        self.assertEqual(self.store.api_usage_details()["items"], [])
        self.fail_get = False
        with patch("msgx.config.api_key", return_value="synthetic-key"):
            self.assertTrue(await pipe._ensure_summary_period(*args, row["next_attempt_at"]+1, {}))
        self.assertEqual(self.llm._post.await_count, 1)
        self.assertEqual(len(self.gets), 1)
        self.assertEqual(len(self.store.api_usage_details()["items"]), 1)

    async def test_interrupted_lookup_reports_transport_and_keeps_the_same_response(self):
        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe.llm, pipe.cfg = self.store, self.llm, self.cfg
        pipe._stop = asyncio.Event()
        pipe.summarizer = Summarizer(self.cfg, self.store, self.llm)
        pipe._init_summary_scheduler()
        args = ("daily", date(2026,10,8), date(2026,10,9))
        # 假接口接受 POST 后，GET 在正文到达前断开；连接异常的原文不能进日志。
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()), self.assertLogs("msgx.summary_scheduler", level="INFO") as logs:
            self.assertFalse(await pipe._ensure_summary_period(*args, 100, {}))
        self.assertIn("ClientPayloadError", "".join(logs.output))
        self.assertIn("下次查询同一响应", "".join(logs.output))
        self.assertNotIn("模拟正文断线", "".join(logs.output))
        self.assertNotIn("自动日报失败", "".join(logs.output))
        self.assertEqual((len(self.posts), len(self.gets)), (1,1))
        self.store.claim_summary_job(*self.key, 200, resume=True)
        pipe._set_summary_schedule("running", "正在取回", *args)
        active = pipe.summary_schedule_status()
        self.assertTrue(active["awaiting_response"])
        self.assertIn("正在查询原响应", active["message"])
        self.assertFalse(active["failures"])
        self.assertEqual(self.store.api_usage_details()["items"], [])

    async def test_scheduler_retrieval_does_not_consume_generation_attempt(self):
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(BackgroundResponsePending):
                await self.run_daily()
        self.store.save_summary_job(*self.key, "running", now=100, attempts=3)
        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe.llm = self.store, self.llm
        pipe._summary_recovered = False
        pipe._stop = asyncio.Event()
        pipe._summary_wake = asyncio.Event()
        pipe._recover_summary_jobs(101)
        self.assertEqual(self.store.summary_job(*self.key)["state"], "pending")
        pipe.summarizer = SimpleNamespace(run_period=AsyncMock(side_effect=BackgroundResponsePending("继续取回")))
        pipe.llm.snapshot = lambda: (_ for _ in ()).throw(AssertionError("取回结果不检查新请求预算"))
        self.assertFalse(await pipe._ensure_summary_period("daily", date(2026, 10, 8), date(2026, 10, 9), 102, {}))
        job = self.store.summary_job(*self.key)
        self.assertEqual(job["attempts"], 3)
        self.assertEqual(job["state"], "retry")
        self.assertAlmostEqual(job["next_attempt_at"], 162, delta=1)

    async def test_flex_fallback_tier_survives_restart_without_response_tier(self):
        responses = [SimpleNamespace(status=429, headers={}, text=AsyncMock(return_value=json.dumps(
            {"error": {"code": "resource_unavailable"}}))), response("queued")]

        @asynccontextmanager
        async def post(url, **options):
            self.posts.append((url, json.loads(options["data"])))
            yield responses.pop(0)

        self.llm.session.return_value.post = post
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(BackgroundResponsePending):
                await self.run_daily()
        saved = self.store.summary_request(self.key)
        self.assertEqual(saved["metadata"]["submitted_service_tier"], "default")
        self.store.close()
        self.store = Store(self.folder / "messages.db")
        self.llm.store = self.store

        @asynccontextmanager
        async def get(url, **options):
            self.gets.append(url)
            item = response("completed")
            value = json.loads(await item.text())
            value.pop("service_tier")
            item.text = AsyncMock(return_value=json.dumps(value))
            yield item

        with patch("msgx.config.api_key", return_value="synthetic-key"), patch.object(LLM, "session", AsyncMock(return_value=SimpleNamespace(post=post, get=get))):
            await self.run_daily()
        self.assertEqual([body["service_tier"] for _, body in self.posts], ["flex", "default"])
        ledger = self.store.api_usage_details()["items"]
        self.assertEqual(len(ledger), 1)
        self.assertEqual(json.loads(ledger[0]["pricing"])["requested_service_tier"], "default")
        self.assertAlmostEqual(ledger[0]["cost_cny"], (80*.1+20*.01+10*.5)/1_000_000*7)

    async def test_creation_without_id_stays_blocked_until_confirmed(self):
        self.llm._post = AsyncMock(side_effect=AmbiguousResponseError("提交中断，未收到 ID"))
        with self.assertRaises(AmbiguousResponseError):
            await self.run_daily()
        with self.assertRaises(AmbiguousResponseError):
            await self.run_daily()
        self.store.save_summary_job(*self.key, "running", now=100, attempts=1)
        pipe = Pipeline.__new__(Pipeline)
        pipe.store = self.store
        pipe._summary_recovered = False
        pipe._summary_wake = asyncio.Event()
        pipe._recover_summary_jobs(101)
        self.assertEqual(self.store.summary_job(*self.key)["state"], "blocked")
        pipe.retry_summary_job(*self.key, confirmed=True, revision=101)
        self.assertIsNone(self.store.summary_request(self.key))
        self.assertEqual(self.llm._post.await_count, 1)

    async def test_chunk_checkpoint_resume_does_not_repeat_completed_parts(self):
        summarizer = Summarizer(self.cfg, self.store, self.llm)
        summarizer._request_key = self.key
        blocks = [(str(i) + "资料" * 35, [i]) for i in range(5)]
        summarizer._report_info = {"prepared": dict(system="归纳", blocks=blocks, header="", output_tokens=20, input_limit=250)}
        sent = []
        async def post(payload):
            sent.append(payload["messages"][1]["content"])
            return await self.llm._read_response(response("queued", identity=f"resp_{len(sent)}"))
        self.llm._post = post
        async def get(identity):
            if identity == "resp_2" and self.fail_get:
                raise BackgroundResponsePending("模拟第二块断线")
            return await self.llm._read_response(response("completed", text="归纳结果", identity=identity))
        self.llm._retrieve_response = get
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(BackgroundResponsePending):
                await summarizer._summarize_blocks(**summarizer._report_info["prepared"])
            self.fail_get = False
            result = await summarizer._summarize_blocks(**summarizer._report_info["prepared"])
        self.assertEqual(result, "归纳结果")
        self.assertEqual(len(sent), len(set(sent)), "已完成分块和已接受的分块都不得重新提交")
        self.assertGreater(len(sent), 2)

    async def test_terminal_failure_is_not_saved_as_report_or_reposted(self):
        failed = response("failed")
        body = json.loads(await failed.text())
        body["error"] = {"type":"server_error", "code":"server_error", "message":"不应回显的原始错误"}
        failed.text = AsyncMock(return_value=json.dumps(body))
        self.llm._retrieve_response = AsyncMock(return_value=await self.llm._read_response(failed))
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            for _ in range(2):
                with self.assertRaisesRegex(IncompleteResponse, "服务端生成失败.*server_error") as err:
                    await self.run_daily()
                self.assertNotIn("输出额度", str(err.exception))
        self.assertEqual(len(self.posts), 1)
        ledger = self.store.api_usage_details()["items"]
        self.assertEqual(len(ledger), 1)
        self.assertIsNone(ledger[0]["cost_cny"])
        self.assertIn("server_error", ledger[0]["status"])
        saved = self.store.summary_request(self.key)
        self.assertNotIn("不应回显", json.dumps(saved["result"],ensure_ascii=False))
        self.store.save_summary_job(*self.key, "blocked", now=100, error=str(err.exception))
        self.assertEqual(self.store.summary_jobs_in_state("blocked")[0]["recovery_action"], "terminal")
        with self.assertRaises(ValueError):
            self.store.retry_summary_job(*self.key, 100, 105, mode="retrieve")
        self.assertTrue(self.store.retry_summary_job(*self.key, 100, 110, mode="regenerate"))
        self.assertEqual(self.store.replacement_snapshot(self.key)["report_info"], saved["metadata"]["report_info"])
        archived = self.store.conn.execute("SELECT prior_status, error_code FROM summary_request_replacements").fetchone()
        self.assertEqual(tuple(archived), ("failed","server_error"))
        self.assertIsNone(self.store.summary_for_window("daily", *Pipeline._period_bounds(date(2026, 10, 8), date(2026, 10, 9))))
        self.store.conn.execute("DELETE FROM messages")
        self.store.conn.commit()
        self.fail_get = False
        with patch("msgx.config.api_key", return_value="synthetic-key"), patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            report = await self.run_daily()
        self.assertEqual(report["content"], self.response_text)
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0][1]["input"], self.posts[1][1]["input"])
        self.assertEqual(len(self.store.api_usage_details()["items"]), 2)
        self.assertIsNone(self.store.replacement_snapshot(self.key))

    async def test_cancellation_after_ack_preserves_retrievable_task(self):
        self.llm._retrieve_response = AsyncMock(side_effect=asyncio.CancelledError)
        with patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(asyncio.CancelledError):
                await self.run_daily()
        self.assertEqual(self.store.summary_request(self.key)["response_id"], "resp_test")
        self.assertEqual(self.store.api_usage_details()["items"], [])

    async def test_retrieval_rejection_keeps_id_without_false_unknown_bill(self):
        self.cfg["llm"]["credential_store"] = True
        self.cfg["active_api_profile"] = "original"
        keys = {"original":"synthetic-first", "other":"synthetic-other"}
        headers_seen = []
        @asynccontextmanager
        async def get(url, **options):
            headers_seen.append(options["headers"]["Authorization"])
            if len(headers_seen) == 1:
                yield SimpleNamespace(status=401, headers={}, text=AsyncMock(return_value='{"error":{"code":"invalid_api_key"}}'))
            else:
                yield response("completed")
        self.llm.session.return_value.get = get
        with patch("msgx.credentials.read", side_effect=lambda url, profile_id: keys[profile_id]), \
                patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(APIRequestRejected):
                await self.run_daily()
            self.assertEqual(self.store.summary_request(self.key)["response_id"], "resp_test")
            self.assertEqual(self.store.api_usage_details()["items"], [])
            self.cfg["active_api_profile"] = "other"
            with self.assertRaises(APIRequestRejected):
                await self.run_daily()
            keys["original"] = "synthetic-fixed"
            self.assertEqual((await self.run_daily())["content"], "完整摘要")
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(headers_seen, ["Bearer synthetic-first", "Bearer synthetic-fixed"])
        self.assertEqual(len(self.store.api_usage_details()["items"]), 1)

    async def test_invalid_summary_key_rotate_then_confirm_completes_original_day(self):
        from msgx import credentials
        self.cfg["llm"]["credential_store"] = True
        self.cfg["active_api_profile"] = "summary_owner"
        del self.llm.snapshot  # 验证真实快照会重新读取该档案的凭据。
        vault = ["synthetic-invalid"]
        attempts = []
        @asynccontextmanager
        async def post(url, **options):
            attempts.append(options["headers"]["Authorization"])
            if len(attempts) == 1:
                yield SimpleNamespace(status=401, headers={"x-request-id":"req_auth"},
                                      text=AsyncMock(return_value='{"error":{"code":"invalid_api_key"}}'))
            else:
                yield response("completed")
        self.llm.session.return_value.post = post
        pipe = Pipeline.__new__(Pipeline)
        pipe.cfg, pipe.store, pipe.llm = self.cfg, self.store, self.llm
        pipe._stop = asyncio.Event()
        pipe.summarizer = Summarizer(self.cfg, self.store, self.llm)
        pipe._init_summary_scheduler()
        d0, d1 = (date.fromisoformat(s) for s in self.key[1:])
        with patch.object(credentials, "read", side_effect=lambda url, profile_id: vault[0]), \
                patch("msgx.prefs.load_from_env", return_value=None):
            self.assertFalse(await pipe._ensure_summary_period("daily", d0, d1, 1000, {}))
            job = self.store.summary_job(*self.key)
            self.assertEqual((job["state"],job["attempts"]), ("blocked",1))
            self.assertIn("summary_owner", job["error"])
            self.assertIsNone(self.store.summary_request(self.key))
            with self.assertRaisesRegex(ValueError, "认证失败"):
                pipe.retry_summary_job(*self.key, confirmed=True, revision=job["updated_at"])
            vault[0] = ""
            with self.assertRaisesRegex(ValueError, "summary_owner.*尚未配置密钥"):
                pipe.retry_summary_job(*self.key, confirmed=True, revision=job["updated_at"])
            self.assertEqual(self.store.summary_job(*self.key)["state"], "blocked")
            self.assertEqual(len(attempts), 1)
            vault[0] = "synthetic-corrected"
            self.assertEqual(pipe.retry_summary_job(*self.key, confirmed=True, revision=job["updated_at"])["state"], "pending")
            self.assertTrue(await pipe._ensure_summary_period("daily", d0, d1, 2000, {}))
        self.assertEqual(attempts, ["Bearer synthetic-invalid","Bearer synthetic-corrected"])
        self.assertEqual(self.store.summary_job(*self.key)["state"], "done")
        self.assertEqual(self.store.summary_for_window("daily", *pipe._period_bounds(d0,d1))["content"], "完整摘要")


if __name__ == "__main__":
    unittest.main()
