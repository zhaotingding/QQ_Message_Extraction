"""摘要只读接口、停用入口与确认恢复：只用内存库、隔离 HTTP 和模拟响应。"""
import asyncio
import json
import sys
import unittest
import copy
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from aiohttp import web, ClientPayloadError
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx.llm import LLM, AmbiguousResponseError
from msgx.pipeline import Pipeline
from msgx.store import Store
from msgx.config import DEFAULTS
from msgx import api_settings
from msgx.onebot import _summary_dates, _summary_days, _summary_now, _summary_retry, _summary_regenerate


class SummaryReadEndpointTests(unittest.IsolatedAsyncioTestCase):
    def test_date_validation(self):
        self.assertEqual(_summary_dates("2026-09-24", "2026-09-24"),
                         ("2026-09-24", "2026-09-24"))  # 同一天是有效查询范围。
        for start, end in (("2026-09-25", "2026-09-24"), ("2026-09-24", "x"),
                           ("20260924", "2026-09-24")):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                _summary_dates(start, end)  # 拒绝倒置范围与非标准日期。

    async def test_manual_summary_is_gone_without_reading_body_or_accessing_pipeline(self):
        for kind in ("digest", "full", "range", "by_date", "periodic", "daily", "typo"):
            request = SimpleNamespace(
                app={}, query={"kind": kind, "hours": "72"}, can_read_body=True,
                json=AsyncMock(side_effect=AssertionError("已停用入口不能读取生成参数")),
            )  # 不提供管道：任何尝试调度或生成都会立即失败。
            response = await _summary_now(request)  # 验证实际注册的旧 HTTP 入口。
            self.assertEqual(response.status, 410)
            self.assertIn("自动计划", json.loads(response.text)["error"])
            request.json.assert_not_awaited()  # force 参数不能恢复已移除的生成入口。

    async def test_days_status_is_read_only(self):
        summarizer = Mock(spec_set=["daily_status"])  # 唯一可用能力是查询，不允许调用生成方法。
        summarizer.daily_status.return_value = {"days": [], "latest_daily": None}
        request = SimpleNamespace(
            app={"pipe": SimpleNamespace(summarizer=summarizer)},
            query={"start_date": "2026-09-23", "end_date": "2026-09-24"},
        )
        self.assertEqual((await _summary_days(request)).status, 200)
        summarizer.daily_status.assert_called_once_with("2026-09-23", "2026-09-24")
        summarizer.daily_status.side_effect = ValueError("最多 31 天")  # 业务范围错误需反馈为请求错误。
        self.assertEqual((await _summary_days(request)).status, 400)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.pipe = Pipeline.__new__(Pipeline)
        self.pipe.store = self.store
        self.pipe._summary_wake = asyncio.Event()
        self.key = ("daily", "2026-10-03", "2026-10-04")
        self.store.save_summary_job(*self.key, "blocked", now=100, attempts=3, error="连接中断，用量未知")

    def test_confirmation_and_latest_failure_required(self):
        for confirmed, revision in ((False, 100), (True, 99)):
            with self.assertRaises(ValueError):
                self.pipe.retry_summary_job(*self.key, confirmed=confirmed, revision=revision)
        self.assertEqual(self.store.summary_job(*self.key)["state"], "blocked")
        self.assertFalse(self.pipe._summary_wake.is_set())

    def test_old_database_rechecks_a_legacy_404_and_rejects_a_second_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE summary_requests(kind TEXT,start_date TEXT,end_date TEXT,response_id TEXT,"
                        "request_id TEXT,started_at REAL,metadata TEXT,result TEXT,accounted INTEGER,"
                        "PRIMARY KEY(kind,start_date,end_date))")
            old.execute("CREATE TABLE summary_request_replacements(kind TEXT,start_date TEXT,end_date TEXT,"
                        "response_id TEXT,request_id TEXT,started_at REAL,confirmed_at REAL,profile_id TEXT,"
                        "model TEXT,signature TEXT,metadata TEXT,PRIMARY KEY(kind,start_date,end_date,response_id,confirmed_at))")
            info = {"signature":"old", "api":{"model":"example"}, "active_api_profile":"test",
                    "report_info":{"prepared":{"blocks":[["原材料",[3]]]}}}
            old.execute("INSERT INTO summary_requests VALUES(?,?,?,?,?,?,?,?,?)",
                        (*self.key,"resp_legacy","req_legacy",90,json.dumps(info),"",0))
            old.commit()
            old.close()
            first = Store(path)
            second = Store(path)
            try:
                first.save_summary_job(*self.key, "blocked", now=100, attempts=0, error="HTTP 404：API 请求未成功")
                self.assertEqual(first.summary_jobs_in_state("blocked")[0]["recovery_action"], "retrieve")
                for db in (first, second):
                    with self.assertRaises(ValueError):
                        db.retry_summary_job(*self.key, 100, 101, mode="regenerate")
                    self.assertEqual(db.summary_job(*self.key)["state"], "blocked")
                first.mark_response_missing(self.key, "resp_legacy")
                first.retry_summary_job(*self.key, 100, 101)  # 旧界面的通用确认仍然保留原响应。
                self.assertEqual(second.summary_request(self.key)["response_id"], "resp_legacy")
                first.save_summary_job(*self.key, "blocked", now=105, error="找不到原响应")
                first.mark_response_missing(self.key, "resp_legacy")
                first.conn.execute("CREATE TEMP TRIGGER fail_replace BEFORE DELETE ON summary_requests "
                                   "BEGIN SELECT RAISE(ABORT,'模拟入队中断'); END")
                with self.assertRaises(sqlite3.IntegrityError):
                    first.retry_summary_job(*self.key, 105, 106, mode="regenerate")
                self.assertEqual(second.summary_job(*self.key)["state"], "blocked")
                self.assertEqual(second.summary_request(self.key)["response_id"], "resp_legacy")
                self.assertIsNone(second.replacement_snapshot(self.key))
                first.conn.execute("DROP TRIGGER fail_replace")
                self.assertTrue(first.retry_summary_job(*self.key, 105, 107, mode="regenerate"))
                self.assertFalse(second.retry_summary_job(*self.key, 105, 108, mode="regenerate"))
                self.assertEqual(second.replacement_snapshot(self.key), info)
                self.assertIsNone(second.summary_request(self.key))
                self.assertEqual(second.conn.execute("SELECT count(*) FROM summary_request_replacements").fetchone()[0], 1)
                self.assertEqual(tuple(second.conn.execute("SELECT prior_status,error_code FROM summary_request_replacements").fetchone()),
                                 ("not_found",""))
            finally:
                second.close()
                first.close()

    def test_confirmed_retry_wakes_scheduler_and_duplicate_is_rejected(self):
        result = self.pipe.retry_summary_job(*self.key, confirmed=True, revision=100)
        self.assertEqual(result["state"], "pending")
        self.assertTrue(self.pipe._summary_wake.is_set())
        self.assertEqual(self.store.summary_job(*self.key)["attempts"], 0)
        with self.assertRaises(ValueError):
            self.pipe.retry_summary_job(*self.key, confirmed=True, revision=100)
        self.store.save_summary_job(*self.key, "blocked", now=200, attempts=1)
        with self.assertRaises(ValueError):
            self.pipe.retry_summary_job(*self.key, confirmed=True, revision=100)

    def test_existing_report_is_reused_without_new_request(self):
        start, end = self.pipe._period_bounds(date(2026, 10, 3), date(2026, 10, 4))
        self.store.add_summary("digest", start, end, 1, "已经完成", "daily")
        self.assertEqual(self.pipe.retry_summary_job(*self.key, confirmed=True, revision=100)["state"], "done")
        self.assertEqual(self.store.summary_job(*self.key)["attempts"], 3)

    def test_legacy_failed_result_uses_provider_status_and_keeps_original_input(self):
        meta = {"signature":"signature", "api":{"model":"fixture"}, "active_api_profile":"test",
                "report_info":{"prepared":{"blocks":[["旧稿的原材料",[1]]]}}}
        self.store.start_summary_request(self.key, meta, 80)
        self.store.update_summary_request(self.key, response_id="resp_failed",
            result={"response_status":"failed","choices":[{"finish_reason":"incomplete","message":{"content":""}}]})
        # 未记账的终态优先本地恢复。兼容旧响应里误报 incomplete 的 finish_reason。
        with self.assertRaises(ValueError):
            self.store.retry_summary_job(*self.key,100,101,mode="regenerate")
        self.assertEqual(self.store.summary_request(self.key)["result"]["response_status"],"failed")
        self.store.conn.execute("UPDATE summary_requests SET accounted=1")
        self.store.conn.commit()
        self.store.save_summary_job(*self.key, "blocked", now=110, error="模型输出未完成，请检查输出额度")
        self.pipe.summary_schedule = dict(kind=self.key[0],start_date=self.key[1],end_date=self.key[2],state="blocked")
        view = self.pipe.summary_schedule_status()
        self.assertEqual(view["failures"][0]["recovery_action"], "terminal")
        self.assertIn("服务端生成失败",view["message"])
        self.assertNotIn("输出额度",view["failures"][0]["error"])
        with self.assertRaises(ValueError):
            self.pipe.retry_summary_job(*self.key,confirmed=True,revision=110)
        self.pipe.retry_summary_job(*self.key,confirmed=True,revision=110,mode="regenerate")
        self.assertEqual(self.store.replacement_snapshot(self.key),meta)
        self.assertEqual(tuple(self.store.conn.execute("SELECT prior_status,error_code FROM summary_request_replacements").fetchone()),
                         ("failed",""))

    def test_interrupted_replacement_with_unknown_submission_needs_confirmation_again(self):
        meta = {"signature":"sig", "active_api_profile":"test", "api":{"model":"fixture"},
                "report_info":{"prepared":{"blocks":[["保存的材料",[]]]}}}
        self.store.start_summary_request(self.key, meta, 80)
        self.store.update_summary_request(self.key, response_id="resp_old")
        self.store.mark_response_missing(self.key, "resp_old")
        self.pipe.retry_summary_job(*self.key, confirmed=True, revision=100, mode="regenerate")
        self.assertTrue(self.store.claim_summary_job(*self.key, 110))
        self.store.start_summary_request(self.key, meta, 111)  # 新 POST 的登记已落盘，但还没有返回 ID。
        self.pipe._summary_recovered = False
        self.pipe._recover_summary_jobs(115)
        job = self.store.summary_job(*self.key)
        self.assertEqual(job["state"], "blocked")
        self.assertIn("费用不明", job["error"])
        self.assertEqual(self.store.replacement_snapshot(self.key), meta)
        with self.assertRaises(ValueError):
            self.pipe.retry_summary_job(*self.key, confirmed=True, revision=115, mode="regenerate")
        self.assertEqual(self.store.summary_job(*self.key)["state"], "blocked")


def response(events):
    async def lines():
        for event in events:
            if isinstance(event, Exception):
                raise event
            value = event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
            yield ("data: " + value + "\n").encode()
            yield b"\n"
    return SimpleNamespace(status=200, headers={"Content-Type": "text/event-stream", "x-request-id": "req_test"}, content=lines())


class ChatStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_summary_uses_stream_long_timeout_and_records_usage(self):
        cfg = api_settings.apply(copy.deepcopy(DEFAULTS), {**api_settings.DEFAULTS, "service_tier": "default"})
        cfg["llm"].update(protocol="chat_completions", credential_store=False)
        store = Store(":memory:")
        self.addCleanup(store.close)
        llm = LLM(cfg, store)
        llm.configure("synthetic-key")
        sent = []
        events = [{"choices": [{"index": 0, "delta": {"content": "完整摘要"}, "finish_reason": "stop"}]},
                  {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5}}, "[DONE]"]
        @asynccontextmanager
        async def post(url, **kwargs):
            sent.append(kwargs)
            yield response(events)
        llm.session = AsyncMock(return_value=SimpleNamespace(post=post))
        self.assertEqual(await llm.chat("x", "y", require_complete=True, purpose="摘要总结"), "完整摘要")
        self.assertTrue(json.loads(sent[0]["data"])["stream"])
        self.assertEqual(json.loads(sent[0]["data"])["stream_options"], {"include_usage": True})
        self.assertEqual(sent[0]["timeout"].total, 600)
        self.assertEqual(sent[0]["timeout"].sock_read, 180)
        self.assertEqual(store.api_usage_details()["items"][0]["in_tokens"], 100)
        events[:] = [ClientPayloadError("private-body-secret")]
        with self.assertRaises(AmbiguousResponseError) as caught:
            await llm.chat("x", "y", require_complete=True)
        self.assertIn("ClientPayloadError", str(caught.exception))
        self.assertIn("接收响应正文", str(caught.exception))
        self.assertNotIn("private-body-secret", str(caught.exception))
        self.assertEqual(len(sent), 2, "中断后不得自动再发")
        self.assertEqual(store.api_usage_details()["items"][0]["request_id"], "req_test")

    async def test_text_finish_and_usage_are_combined(self):
        llm = LLM({"llm": {}}, None)
        data = await llm._read_chat_stream(response([
            {"choices": [{"index": 0, "delta": {"content": "完整"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {"content": "摘要"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 5}, "service_tier": "default"},
            "[DONE]"]))
        self.assertEqual(data["choices"][0]["message"]["content"], "完整摘要")
        self.assertEqual(data["usage"]["prompt_tokens"], 100)
        self.assertEqual(data["request_id"], "req_test")

    async def test_truncated_stream_is_not_a_complete_report(self):
        llm = LLM({"llm": {}}, None)
        for events in ([{"choices": [{"index": 0, "delta": {"content": "残缺"}}]}],
                       [{"choices": [{"index": 0, "delta": {"content": "残缺"}}]}, "[DONE]"],
                       ["invalid JSON"]):
            with self.assertRaises(AmbiguousResponseError):
                await llm._read_chat_stream(response(events))


class RetryEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_confirmation_origin_and_duplicate_guards(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        pipe = Pipeline.__new__(Pipeline)
        pipe.store, pipe._summary_wake = store, asyncio.Event()
        key = ("daily", "2026-10-03", "2026-10-04")
        store.save_summary_job(*key, "blocked", now=100, attempts=1)
        app = web.Application()
        app["cfg"], app["pipe"] = {"onebot": {"access_token": "local-token"}}, pipe
        app.router.add_post("/summary/retry", _summary_retry)
        app.router.add_post("/summary/regenerate", _summary_regenerate)
        async with TestClient(TestServer(app)) as client:
            body = dict(kind=key[0], start_date=key[1], end_date=key[2], updated_at=100, confirmed=True)
            self.assertEqual((await client.post("/summary/retry", json=body)).status, 403)
            headers = {"Authorization": "Bearer local-token"}
            # 新端点需要本机授权和明确确认；普通失败或历史界面文案不足以开启替换。
            self.assertEqual((await client.post("/summary/regenerate", json=body)).status, 403)
            self.assertEqual((await client.post("/summary/regenerate", json=body, headers={**headers, "Origin": "https://invalid.test"})).status, 403)
            self.assertEqual((await client.post("/summary/regenerate", json={**body, "confirmed": 1}, headers=headers)).status, 409)
            self.assertEqual((await client.post("/summary/regenerate", json=body, headers=headers)).status, 409)
            self.assertEqual((await client.post("/summary/retry", json={**body, "retrieve_only":True}, headers=headers)).status, 409)
            self.assertEqual(store.summary_job(*key)["state"], "blocked")
            self.assertEqual((await client.post("/summary/retry", json=body, headers={**headers, "Origin": "https://invalid.test"})).status, 403)
            self.assertEqual((await client.post("/summary/retry", json={**body, "confirmed": False}, headers=headers)).status, 409)
            self.assertEqual((await client.post("/summary/retry", json=body, headers=headers)).status, 200)
            self.assertEqual((await client.post("/summary/retry", json=body, headers=headers)).status, 409)
            self.assertEqual(store.summary_job(*key)["state"], "pending")


if __name__ == "__main__":
    unittest.main()
