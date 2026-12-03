"""API 安全与 Responses 离线回归：全部使用虚构密钥和模拟响应。"""
import asyncio
import copy
import io
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from threading import RLock
import sys
import tempfile
import unittest
import uuid
from datetime import date
import aiohttp
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx import api_settings, credentials, prefs, security
from msgx.config import DEFAULTS, api_key
from msgx.llm import LLM, IncompleteResponse, APIRequestRejected, CredentialNotSubmitted
from msgx.pipeline import Pipeline
from msgx.store import Store
from msgx.summarize import model_limits, Summarizer

KEY = "sk-msgx-test-NOT-A-REAL-KEY-123456789"


class Response:
    def __init__(self, data, status=200, stream=False):
        self.data, self.status = data, status
        self.headers = {"Content-Type": "text/event-stream" if stream else "application/json"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def text(self):
        return json.dumps(self.data)

    @property
    def content(self):
        async def events():
            for event in self.data:
                # 模拟一个 SSE 事件由多个 data 行组成，支持 UTF-8 中文。
                value = json.dumps(event, ensure_ascii=False, indent=2)
                for line in value.splitlines():
                    yield ("data: " + line + "\n").encode()
                yield b"\n"
        return events()


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = api_settings.apply(copy.deepcopy(DEFAULTS), {**api_settings.DEFAULTS, "service_tier": "default"})
        root = Path(self.tmp.name)
        self.cfg["app"].update(db_path=str(root / "test.db"), media_dir=str(root / "media"), report_dir=str(root / "reports"))
        self.store = Store(self.cfg["app"]["db_path"])
        self.llm = LLM(self.cfg, self.store)
        self.llm.configure(KEY)
        self.credential_patch = patch.object(credentials, "read", return_value=KEY)
        self.credential_patch.start()

    async def asyncTearDown(self):
        self.credential_patch.stop()
        await self.llm.close()
        self.store.close()
        self.tmp.cleanup()

    def response(self, status="completed"):
        return {"status": status, "output": [{"type": "reasoning", "summary": []},
                {"type": "message", "content": [{"type": "output_text", "text": "完整摘要"}]}],
                "usage": {"input_tokens": 1000, "output_tokens": 100,
                          "input_tokens_details": {"cached_tokens": 400}}}

    async def test_flex_defaults_save_and_legacy_profile_loading(self):
        old = {k: v for k, v in api_settings.DEFAULTS.items() if k != "service_tier"}
        profiles, _ = api_settings.catalog({}, {"api_profiles": {"openai": old}})
        self.assertEqual(profiles["openai"]["service_tier"], "flex")
        self.assertEqual(profiles["deepseek"]["service_tier"], "default")
        self.assertEqual(api_settings.validate({**old, "base_url": "https://custom.invalid/v1"})["service_tier"], "default")
        path = Path(self.tmp.name) / "prefs.yaml"
        for tier in ("flex", "default"):
            profiles["openai"]["service_tier"] = tier
            prefs.save({"api_profiles": profiles, "active_api_profile": "openai"}, path)
            loaded, _ = api_settings.catalog({}, prefs.load_raw(path))
            self.assertEqual(loaded["openai"]["service_tier"], tier)
        with self.assertRaises(ValueError):
            api_settings.validate({"service_tier": "typo"})

    async def test_flex_request_both_protocols_timeout_and_accounting(self):
        self.cfg["api"]["service_tier"] = "flex"
        for protocol in ("responses", "chat_completions"):
            self.llm.llm["protocol"] = protocol
            for returned in ("flex", "default", ""):
                value = self.response() if protocol == "responses" else {
                    "choices": [{"message": {"content": "完整摘要"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                              "prompt_tokens_details": {"cached_tokens": 400}}}
                if returned:
                    value["service_tier"] = returned
                session = Mock()
                session.post.return_value = Response(value)
                with patch.object(self.llm, "session", AsyncMock(return_value=session)):
                    await self.llm.chat("x", "y", require_complete=True, purpose="摘要总结")
                sent = session.post.call_args.kwargs
                self.assertEqual(json.loads(sent["data"])["service_tier"], "flex")
                self.assertEqual(sent["timeout"].total, 900)
                self.assertEqual(sent["timeout"].sock_read, 900)
                row = self.store.api_usage_details()["items"][0]
                multiplier = 1 if returned == "default" else .5
                self.assertAlmostEqual(row["cost_usd"], (600 * .1 + 400 * .01 + 100 * .5) / 1000000 * multiplier)
                self.assertEqual(row["service_tier"], returned)
                self.assertEqual(json.loads(row["pricing"])["requested_service_tier"], "flex")
                if not returned:
                    self.assertIn("按请求Flex估算", row["status"])
        self.assertAlmostEqual(self.llm.cost_cny(1000, 100), self.llm.cost_cny(1000, 100, service_tier="default") * .5)
        # 图片请求不启用摘要流式，但同样使用 Flex 等待上限。
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm._post_once({"model": "gpt-6-luna", "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]}], "stream": False})
        self.assertEqual(session.post.call_args.kwargs["timeout"].total, 900)

    async def test_flex_capacity_falls_back_immediately_and_other_429_keeps_backoff(self):
        from msgx.llm import RetryableRequestError
        self.cfg["api"]["service_tier"] = "flex"
        session = Mock()
        session.post.side_effect = [Response({"error": {"code": "resource_unavailable"}}, status=429), Response(self.response())]
        with patch.object(self.llm, "session", AsyncMock(return_value=session)), \
                patch("msgx.llm.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await self.llm.chat("x", "y", require_complete=True)
        self.assertEqual([json.loads(call.kwargs["data"])["service_tier"] for call in session.post.call_args_list], ["flex", "default"])
        sleep.assert_not_awaited()
        row = self.store.api_usage_details()["items"][0]
        self.assertIn("Flex资源不足已转Standard", row["status"])
        self.assertEqual(json.loads(row["pricing"])["requested_service_tier"], "default")
        self.assertAlmostEqual(row["cost_usd"], (600*.1+400*.01+100*.5)/1_000_000)
        self.assertEqual(self.cfg["api"]["service_tier"], "flex")  # 不修改共享配置或其他在途调用。
        session.reset_mock()
        session.post.side_effect = None
        session.post.return_value = Response({"error": {"code": "rate_limit_exceeded"}}, status=429)
        with patch.object(self.llm, "session", AsyncMock(return_value=session)), \
                patch("msgx.llm.asyncio.sleep", new_callable=AsyncMock) as sleep:
            with self.assertRaises(RetryableRequestError):
                await self.llm._post({"model": "gpt-6-luna", "messages": [], "max_tokens": 100}, retries=3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])
        self.assertEqual(session.post.call_count, 3)
        self.assertTrue(all(json.loads(call.kwargs["data"])["service_tier"] == "flex" for call in session.post.call_args_list))
        self.llm.llm.update(base_url="https://api.deepseek.com", protocol="chat_completions")
        session.post.reset_mock()
        session.post.return_value = Response({"choices": []})
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm._post_once({"model": "deepseek-flash", "messages": []})
        self.assertNotIn("service_tier", json.loads(session.post.call_args.kwargs["data"]))
        self.assertNotIn("timeout", session.post.call_args.kwargs)

    async def test_ambiguous_flex_failure_does_not_switch_to_standard(self):
        from msgx.llm import AmbiguousResponseError
        self.cfg["api"]["service_tier"] = "flex"
        with patch.object(self.llm, "_post_once", AsyncMock(side_effect=AmbiguousResponseError("未知提交"))) as post:
            with self.assertRaises(AmbiguousResponseError):
                await self.llm._post({"model": "gpt-6-luna", "messages": [], "max_tokens": 100})
        self.assertEqual(post.await_count, 1)

    async def test_responses_stream_maps_body_usage_and_price(self):
        session = Mock()
        session.post.return_value = Response([
            {"type": "response.created", "response": {"status": "in_progress"}},
            {"type": "response.completed", "response": self.response()}], stream=True)
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            text = await self.llm.chat("只总结", "正文", require_complete=True, purpose="摘要总结")
        self.assertEqual(text, "完整摘要")
        args, kwargs = session.post.call_args
        self.assertEqual(args[0], "https://api.openai.com/v1/responses")
        self.assertFalse(kwargs["allow_redirects"])
        body = json.loads(kwargs["data"])
        self.assertFalse(body["store"])
        self.assertTrue(body["stream"])
        self.assertEqual(body["reasoning"], {"effort": "none"})
        self.assertNotIn("temperature", body)
        self.assertNotIn(KEY, json.dumps(body))
        cost = (600 * .1 + 400 * .01 + 100 * .5) / 1000000 * 7
        self.assertAlmostEqual(self.store.cost_totals()["cost_cny"], cost)

    async def test_auto_tier_uses_requested_rate(self):
        value = self.response()
        value["service_tier"] = "auto"
        session = Mock()
        session.post.return_value = Response(value)
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", require_complete=True)
        row = self.store.api_usage_details()["items"][0]
        self.assertEqual(row["service_tier"], "auto")
        self.assertGreater(row["cost_cny"], 0)

    async def test_tier_currency_and_utc_accounting_preserve_history(self):
        from datetime import datetime, timezone
        from contextlib import closing
        import sqlite3
        for tier, multiplier in (("default", 1), ("priority", 2), ("fast", 2), ("flex", .5), ("scale", None)):
            value = self.response()
            value["service_tier"] = tier
            response = Response(value)
            response.headers["x-request-id"] = "req_accounting_test"
            session = Mock()
            session.post.return_value = response
            with patch.object(self.llm, "session", AsyncMock(return_value=session)), \
                    patch("msgx.llm.time.time", return_value=datetime(2026, 9, 25, 16, tzinfo=timezone.utc).timestamp()):
                await self.llm.chat("x", "y", purpose="摘要总结")
            body = json.loads(session.post.call_args.kwargs["data"])
            self.assertEqual(body["service_tier"], "default")
            row = self.store.api_usage_details()["items"][0]
            self.assertEqual(row["service_tier"], tier)
            self.assertEqual(row["request_id"], "req_accounting_test")
            self.assertEqual(json.loads(row["pricing"])["currency"], "USD")
            if multiplier is None:
                self.assertIsNone(row["cost_usd"])
                self.assertIsNone(row["cost_cny"])
            else:
                expected = (600 * .1 + 400 * .01 + 100 * .5) / 1000000 * multiplier
                self.assertAlmostEqual(row["cost_usd"], expected)
                self.assertAlmostEqual(row["cost_cny"], expected * 7)
        utc = self.store.api_usage_details(limit=1)["openai_utc_days"][0]
        self.assertEqual(utc["day"], "2026-09-25")
        self.assertEqual(utc["calls"], 5)
        self.assertEqual(utc["unknown_calls"], 1)
        self.assertAlmostEqual(utc["cost_usd"], (600 * .1 + 400 * .01 + 100 * .5) / 1000000 * 5.5)
        self.assertAlmostEqual(self.store.daily_cost_cny("2026-09-26"), utc["cost_cny"])
        # 旧账的原币和服务等级没有证据，迁移不按新费率回算。
        old_path = Path(self.tmp.name) / "old.db"
        with closing(sqlite3.connect(old_path)) as old:
            old.execute("CREATE TABLE api_calls(id INTEGER PRIMARY KEY,ts REAL NOT NULL,purpose TEXT NOT NULL,source_ids TEXT NOT NULL,source_type TEXT NOT NULL,model TEXT NOT NULL,in_tokens INTEGER,out_tokens INTEGER,cache_hit_tokens INTEGER,cost_cny REAL,status TEXT NOT NULL,provider TEXT NOT NULL)")
            old.execute("INSERT INTO api_calls VALUES(1,0,'摘要总结','[]','汇总报告','gpt-6-luna',1000,100,0,1.23,'完成','OpenAI 官方')")
            old.commit()
        migrated = Store(old_path)
        try:
            row = migrated.api_usage_details()["items"][0]
            self.assertEqual(row["cost_cny"], 1.23)
            self.assertIsNone(row["cost_usd"])
            self.assertIsNone(row["cache_write_tokens"])
            self.assertEqual(row["service_tier"], "")
        finally:
            migrated.close()

    async def test_cache_write_replaces_ordinary_input_and_preserves_tokens(self):
        value = self.response()
        value["usage"]["input_tokens_details"]["cache_write_tokens"] = 300
        session = Mock()
        session.post.return_value = Response(value)
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", purpose="摘要总结")
        row = self.store.api_usage_details()["items"][0]
        self.assertEqual(row["cache_write_tokens"], 300)
        self.assertEqual(row["cache_hit_tokens"], 400)
        expected = (300 * .1 + 300 * .125 + 400 * .01 + 100 * .5) / 1000000
        self.assertAlmostEqual(row["cost_usd"], expected)
        self.assertEqual(json.loads(row["pricing"])["cache_write_multiplier"], 1.25)
        self.assertNotIn("缓存写入用量未返回", row["status"])
        self.assertEqual(self.store.api_usage_details()["groups"][0]["cache_write_tokens"], 300)
        # 长输入与服务等级乘数在缓存写入价上统一计算。
        long_expected = (100000 * .1 * 2 + 100000 * .125 * 2 + 100000 * .01 * 2 + 1000 * .5 * 1.5) / 1000000 * 7
        for tier, mult in (("default", 1), ("fast", 2), ("priority", 2), ("flex", .5)):
            self.assertAlmostEqual(self.llm.cost_cny(300000, 1000, 100000,
                                   cache_write_tokens=100000, service_tier=tier), long_expected * mult)
        # 缺字段保留未知并说明估算基础，不倒推历史写入量。
        session.post.return_value = Response(self.response())
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", purpose="摘要总结")
        unknown = self.store.api_usage_details()["items"][0]
        self.assertIsNone(unknown["cache_write_tokens"])
        self.assertIn("缓存写入用量未返回", unknown["status"])
        self.assertGreater(unknown["cost_cny"], 0)
        # Chat Completions 的详情字段也能进入同一账本。
        self.llm.llm["protocol"] = "chat_completions"
        session.post.return_value = Response({"choices": [{"message": {"content": "完整"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                      "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 300}}})
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", purpose="摘要总结")
        chat = self.store.api_usage_details()["items"][0]
        self.assertEqual(chat["cache_write_tokens"], 300)
        self.assertAlmostEqual(chat["cost_usd"], expected)
        # 兼容服务不套用 OpenAI 缓存写入溢价。
        ds = LLM(api_settings.apply(self.cfg, api_settings.catalog({}, {})[0]["deepseek"]), self.store)
        self.assertEqual(ds.cost_cny(1000, 100, cache_write_tokens=600), ds.cost_cny(1000, 100))

    async def test_snapshot_reads_saved_summary_only_without_changing_running_config(self):
        path = Path(self.tmp.name) / "summary-prefs.yaml"
        prefs.save({"summary_target_chars": 2000, "summary_prompt": "新提示词",
                    "filters": {"skip_image_only": True}}, path)
        original = copy.deepcopy(self.cfg)
        with patch.dict(os.environ, {prefs.ENV_PREFS: str(path)}):
            snapshot = self.llm.snapshot()
        self.assertEqual(snapshot.cfg["summary"]["target_chars"], 2000)
        self.assertEqual(snapshot.cfg["summary"]["prompt"], "新提示词")
        self.assertEqual(snapshot.cfg["filters"], original["filters"])
        self.assertEqual(self.cfg, original)
        self.assertIs(snapshot._session_owner, self.llm)

    async def test_report_settings_reset_is_visible_to_next_task_and_preserves_base(self):
        from msgx.summarize import DEFAULT_DIGEST_PROMPT, digest_system
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "desktop"), *sys.path]):
            import settings_api

        folder = Path(self.tmp.name)
        for base_prompt in ("", "项目主配置的写法"):
            with self.subTest(base=base_prompt):
                base = copy.deepcopy(self.cfg)
                base["summary"]["prompt"] = base_prompt
                user = {"summary_prompt": "个人定制写法", "ui": {"theme": "light"}}
                cfg = prefs.apply_to_config(base, user)
                ctx = SimpleNamespace(root=folder, config_path=None, base_cfg=base, cfg=cfg,
                                      prefs_file=folder/"prefs.yaml", prefs_lock=RLock(), reload_config=lambda: None)
                prefs.save(user, ctx.prefs_file)
                worker = LLM(cfg, self.store)
                with patch.dict(os.environ, {prefs.ENV_PREFS: str(ctx.prefs_file)}):
                    frozen = worker.snapshot()
                    fields = {"section": "reports", "summaryPrompt": DEFAULT_DIGEST_PROMPT, "targetChars": "800",
                              "promptEvolution": {"days": 7, "interval_days": 7, "enabled": False}}
                    view = settings_api.handle(ctx, "settings.save", fields)
                    raw = prefs.load_raw(ctx.prefs_file)
                    self.assertEqual(raw["summary_prompt"], DEFAULT_DIGEST_PROMPT if base_prompt else "")
                    self.assertEqual(view["summaryPrompt"], DEFAULT_DIGEST_PROMPT)
                    self.assertEqual(raw["ui"], user["ui"])
                    self.assertEqual(digest_system(800, worker.snapshot().cfg["summary"]["prompt"]), digest_system(800))
                    self.assertEqual(frozen.cfg["summary"]["prompt"], user["summary_prompt"])
                    settings_api.handle(ctx, "settings.save", {**fields, "summaryPrompt": ""})
                    self.assertEqual(worker.snapshot().cfg["summary"]["prompt"], base_prompt)

    async def test_accounting_distinguishes_requested_tier_and_sanitizes_request_ids(self):
        value = self.response()
        value["usage"]["input_tokens_details"]["cache_write_tokens"] = 0
        value["request_id"] = KEY
        response = Response(value)
        response.headers["x-request-id"] = KEY
        session = Mock()
        session.post.return_value = response
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", purpose="摘要总结")
        row = self.store.api_usage_details()["items"][0]
        self.assertEqual(row["request_id"], "")
        self.assertEqual(row["service_tier"], "")
        self.assertIn("服务等级未返回", row["status"])
        self.assertEqual(json.loads(row["pricing"])["service_tier_source"], "request_default")
        self.assertGreater(row["cost_cny"], 0)
        self.assertNotIn(KEY, json.dumps(row))
        # 兼容接口的响应正文也须经过同一诊断标识检查。
        self.llm.llm["protocol"] = "chat_completions"
        response.data = {"choices": [{"message": {"content": "完整"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                         "request_id": "private chat " + KEY}
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            await self.llm.chat("x", "y", purpose="摘要总结")
        row = self.store.api_usage_details()["items"][0]
        self.assertEqual(row["request_id"], "")
        self.assertNotIn(KEY, json.dumps(row))

    async def test_images_and_reasoning_use_responses_format(self):
        self.cfg["api"]["reasoning"] = "high"
        wire = self.llm._responses_payload({"model": "gpt-6-luna", "max_tokens": 2000,
                    "messages": [{"role": "user", "content": [
                        {"type": "text", "text": "配文"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA", "detail": "low"}}]}]})
        self.assertEqual(wire["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual(wire["max_output_tokens"], 2000)
        self.assertEqual(wire["reasoning"]["effort"], "high")
        self.assertNotIn("temperature", wire)

    async def test_redirect_and_error_echo_do_not_leak_or_follow(self):
        for code in (302, 401, 400):
            session = Mock()
            session.post.return_value = Response({"error": {"message": KEY}}, code)
            with patch.object(self.llm, "session", AsyncMock(return_value=session)):
                with self.assertRaises(RuntimeError) as raised:
                    await self.llm.chat("x", "y")
            self.assertNotIn(KEY, str(raised.exception))
            self.assertEqual(session.post.call_count, 1)
            self.assertFalse(session.post.call_args.kwargs["allow_redirects"])

    async def test_chat_output_limit_matches_provider(self):
        for profile in (api_settings.DEFAULTS, api_settings.catalog({}, {})[0]["deepseek"]):
            cfg = api_settings.apply(self.cfg, {**profile, "protocol": "chat_completions"})
            cfg["llm"]["protocol"] = "chat_completions"  # 仅验证旧在途快照兼容；新公开配置已统一Responses。
            llm = LLM(cfg, self.store)
            llm.configure(KEY)
            session = Mock()
            session.post.return_value = Response({"choices": [{"message": {"content": "完整"},
                                                    "finish_reason": "stop"}]})
            with patch.object(llm, "session", AsyncMock(return_value=session)):
                await llm.chat("x", "y", max_tokens=2000, think=False)
            body = json.loads(session.post.call_args.kwargs["data"])
            expected = "max_completion_tokens" if profile is api_settings.DEFAULTS else "max_tokens"
            self.assertEqual(body[expected], 2000)
            self.assertNotIn("max_tokens" if expected == "max_completion_tokens" else "max_completion_tokens", body)

    async def test_http_error_retains_only_safe_diagnostics(self):
        response = Response({"error": {"type": "invalid_request_error", "code": "unsupported_parameter",
                             "param": "max_tokens", "message": KEY + " private chat data:image/png;base64,AAAA"}}, 400)
        response.headers["x-request-id"] = "req_test_123"
        session = Mock()
        session.post.return_value = response
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            with self.assertRaises(RuntimeError) as raised:
                await self.llm.chat("x", "y")
        error = str(raised.exception)
        for value in ("HTTP 400", "unsupported_parameter", "max_tokens", "req_test_123"):
            self.assertIn(value, error)
        for value in (KEY, "private chat", "base64"):
            self.assertNotIn(value, error)
        self.assertEqual(session.post.call_count, 1)
        self.assertIn("unsupported_parameter", self.store.api_usage_details()["items"][0]["status"])
        # 即使服务端把密钥放进结构化字段，也不能进入日志或账本。
        response.data["error"].update(type=KEY, code="Bearer " + KEY, param="data:image/png;base64,AAAA")
        response.headers["x-request-id"] = KEY
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            with self.assertRaises(RuntimeError) as raised:
                await self.llm.chat("x", "y")
        self.assertNotIn(KEY, str(raised.exception))
        self.assertNotIn("base64", str(raised.exception))

    async def test_all_connect_failures_do_not_block_image_budget_but_mixed_errors_do(self):
        from types import SimpleNamespace
        from msgx.llm import RequestNotSent, RetryableRequestError
        self.llm.llm["post_retries"] = 2
        error = aiohttp.ClientConnectorError(SimpleNamespace(host="fixture", port=443, ssl=True),
                                              OSError(10060, "private connection detail"))
        for errors, expected in (([error, error], RequestNotSent),
                                 ([Response({"error": {"code": "unavailable"}}, 503), error], RetryableRequestError)):
            session = Mock()
            session.post.side_effect = errors
            with patch.object(self.llm, "session", AsyncMock(return_value=session)), patch("msgx.llm.asyncio.sleep", new=AsyncMock()):
                with self.assertRaises(expected) as failure:
                    await self.llm.chat("合成材料", "合成问题", purpose="自动图片理解")
            self.assertEqual(type(failure.exception), expected)
            self.assertEqual(session.post.call_count, 2)
            row = self.store.api_usage_details()["items"][0]
            self.assertNotIn("private connection detail", str(failure.exception))
            if expected is RequestNotSent:
                self.assertIn("10060", row["status"])
                self.assertEqual(row["cost_cny"], 0)
                self.assertEqual(self.store.automatic_image_usage()["unknown"], 0)
            else:
                self.assertIsNone(row["cost_cny"])
                self.assertEqual(self.store.automatic_image_usage()["unknown"], 1)

    async def test_rejected_manual_image_preserves_ocr_without_auto_retry(self):
        import hashlib
        from PIL import Image
        from msgx.media import DownloadedImage, MediaWorker
        from msgx.models import Msg
        image = Path(self.tmp.name) / "image.png"
        Image.new("RGB", (16, 16), "white").save(image)
        downloaded = DownloadedImage(image, hashlib.sha256(image.read_bytes()).hexdigest()[:32])
        self.cfg["app"]["media_dir"] = str(Path(self.tmp.name) / "media")
        worker = MediaWorker(self.cfg, self.store, self.llm)
        session = Mock()
        session.post.return_value = Response({"error": {"code": "unsupported_parameter", "param": "max_tokens"}}, 400)
        try:
            row_id = self.store.insert_message(Msg(msg_id="first", group_id="g", text="请看报错[图片]",
                                                   image_urls=[image.as_uri()], msg_type="mixed"))
            image_id = self.store.conn.execute("SELECT id FROM message_images WHERE message_row=?", (row_id,)).fetchone()[0]
            with patch.object(self.llm, "snapshot", return_value=self.llm), \
                    patch.object(self.llm, "session", AsyncMock(return_value=session)), \
                    patch.object(worker, "_download", AsyncMock(return_value=downloaded)), \
                    patch.object(worker, "_ocr_sync", return_value="本地文字"):
                await worker.process_pending()
                self.assertEqual(session.post.call_count, 0)
                result = await worker.manual_vision(image_id)
                self.assertEqual(result["state"], "rejected")
                await worker.process_pending()
            row = self.store.get_message(row_id)
            self.assertEqual(row["vision_state"], "rejected")
            self.assertEqual(row["media_state"], "done")
            self.assertEqual(self.store.get_image(image_id)["ocr_text"], "本地文字")
            self.assertEqual(self.store.get_image(image_id)["vision_state"], "rejected")
            self.assertEqual(session.post.call_count, 1)
            self.assertEqual(self.store.failed_vision(), [])
            duplicate = self.store.insert_message(Msg(msg_id="duplicate", group_id="g", text="相同报错[图片]",
                                                      image_urls=[image.as_uri()], msg_type="mixed"))
            with patch.object(worker, "_download", AsyncMock(return_value=downloaded)), \
                    patch.object(worker, "_ocr_sync", return_value="本地文字"):
                await worker.process_pending()
            self.assertEqual(self.store.get_message(duplicate)["vision_state"], "skipped")
            duplicate_image = self.store.conn.execute(
                "SELECT id FROM message_images WHERE message_row=?", (duplicate,)).fetchone()[0]
            self.assertEqual(self.store.get_image(duplicate_image)["ocr_text"], "本地文字")
            self.assertEqual(session.post.call_count, 1)
        finally:
            await worker.close()

    async def test_openai_image_succeeds_with_modern_chat_limit(self):
        from PIL import Image
        self.llm.llm["protocol"] = "chat_completions"
        image = Path(self.tmp.name) / "image.png"
        Image.new("RGB", (16, 16), "white").save(image)
        def accept_request(url, **kwargs):
            body = json.loads(kwargs["data"])
            self.assertEqual(body["max_completion_tokens"], 2000)
            self.assertNotIn("max_tokens", body)
            self.assertTrue(body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            return Response({"choices": [{"message": {"content": "图片文字"}, "finish_reason": "stop"}],
                             "usage": {"prompt_tokens": 100, "completion_tokens": 10}})
        session = Mock()
        session.post.side_effect = accept_request
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            self.assertEqual(await self.llm.describe_image(image, "提取文字"), ("图片文字", True))
        self.assertEqual(session.post.call_count, 1)

    async def test_non_json_error_is_rejected_without_echo_or_retry(self):
        response = Response({}, 400)
        response.text = AsyncMock(return_value="<html>" + KEY + "private chat</html>")
        session = Mock()
        session.post.return_value = response
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            with self.assertRaisesRegex(RuntimeError, "HTTP 400") as raised:
                await self.llm.chat("x", "y")
        self.assertNotIn("private chat", str(raised.exception))

        self.assertNotIn(KEY, str(raised.exception))
        self.assertEqual(session.post.call_count, 1)

    async def test_image_incomplete_keeps_ocr_marks_attempt_and_disables_thinking(self):
        from PIL import Image
        from msgx.media import MediaWorker
        from msgx.models import Msg
        image = Path(self.tmp.name) / "incomplete-image.png"
        Image.new("RGB", (16, 16), "white").save(image)
        self.cfg["api"]["reasoning"] = "high"
        row_id = self.store.insert_message(Msg(msg_id="incomplete", group_id="g", text="错误截图[图片]", image_urls=["image-test"]))
        image_id = self.store.conn.execute("SELECT id FROM message_images WHERE message_row=?", (row_id,)).fetchone()[0]
        self.store.set_image_result(image_id, media_path=str(image), media_state="done", ocr_text="原始OCR保留")
        worker = MediaWorker(self.cfg, self.store, self.llm)
        session = Mock()
        session.post.return_value = Response(self.response(status="incomplete"))
        try:
            with patch.object(self.llm, "snapshot", return_value=self.llm), patch.object(self.llm, "session", AsyncMock(return_value=session)):
                result = await worker.manual_vision(image_id)
            self.assertEqual(result["state"], "failed")
            saved = self.store.get_image(image_id)
            self.assertEqual(saved["ocr_text"], "原始OCR保留")
            self.assertEqual(saved["vision_text"], "")
            self.assertGreater(saved["vision_requested_at"], 0)
            self.assertEqual(session.post.call_count, 1)
            body = json.loads(session.post.call_args.kwargs["data"])
            self.assertEqual(body["reasoning"]["effort"], "none")
            self.assertIn("未完成", self.store.api_usage_details()["items"][0]["status"])
        finally:
            await worker.close()

    async def test_image_local_precheck_does_not_mark_api_attempt(self):
        callback = Mock()
        with patch.object(self.llm, "budget_ok", return_value=False), patch.object(self.llm, "_accounted_post", new_callable=AsyncMock) as post:
            self.assertEqual(await self.llm.describe_image("unused-file.png", "test", on_submitted=callback), ("", False))
        callback.assert_not_called()
        post.assert_not_awaited()

    async def test_incomplete_or_missing_terminal_is_not_saved_as_complete_or_retried(self):
        for events in ([{"type": "response.incomplete", "response": self.response("incomplete")}],
                       [{"type": "response.output_text.delta", "delta": "半篇"}]):
            session = Mock()
            session.post.return_value = Response(events, stream=True)
            with patch.object(self.llm, "session", AsyncMock(return_value=session)):
                with self.assertRaises(RuntimeError):
                    await self.llm.chat("x", "y", require_complete=True)
            self.assertEqual(session.post.call_count, 1)

    async def test_deleted_key_prevents_next_http_request(self):
        session = Mock()
        with patch.object(credentials, "read", return_value=""), \
                patch.object(self.llm, "session", AsyncMock(return_value=session)):
            with self.assertRaisesRegex(RuntimeError, "未配置安全密钥"):
                await self.llm.chat("x", "y")
        session.post.assert_not_called()

    async def test_portable_credential_identity_and_legacy_isolation(self):
        from msgx import yaml_config
        profile = {**api_settings.DEFAULTS, "account_label": "项目甲"}
        profiles = {"account_a": profile}
        doc = api_settings.export_document(profiles, "account_a", profile)
        with self.assertRaisesRegex(ValueError, "先保存"):
            api_settings.export_document(profiles, "account_a", {**profile, "account_label": "另一账户"})
        wire = yaml_config.dumps(doc)
        self.assertNotIn(KEY, wire)
        restored = api_settings.import_document(yaml_config.loads(wire))
        self.assertEqual((restored["id"], restored["profile"]["account_label"]), ("account_a", "项目甲"))
        self.assertEqual(restored["target"], credentials.target_name(profile["base_url"], "account_a"))
        self.assertEqual(restored["fingerprint"], credentials.fingerprint(KEY))
        with patch.object(credentials, "read", return_value=KEY+"new"):
            with self.assertRaisesRegex(ValueError, "指纹"):
                api_settings.restored_profile({}, restored["id"], restored["profile"], restored["fingerprint"])
        with patch.object(credentials, "read", return_value=""):
            api_settings.restored_profile({}, restored["id"], restored["profile"], restored["fingerprint"])
            self.assertNotIn("fingerprint", api_settings.export_document(profiles, "account_a", profile)["credential_ref"])
        for tampered in ({**doc, "profile_id": "another_id"}, {**doc, "base_url":"https://other.invalid"},
                         {**doc, "api_key":KEY}, {**doc, "credential_ref":{**doc["credential_ref"], "key":KEY}}):
            with self.assertRaises(ValueError) as err:
                api_settings.import_document(tampered)
            self.assertNotIn(KEY, str(err.exception))
        legacy = api_settings.import_document({"provider":"旧配置"})
        self.assertTrue(legacy["legacy"])
        self.assertNotEqual(legacy["id"], "openai")
        self.assertNotEqual(legacy["target"], credentials.target_name(profile["base_url"], "openai"))
        self.assertNotEqual(api_settings.import_document({"provider":"旧配置"})["id"], legacy["id"])

    async def test_desktop_import_is_draft_until_save_and_runtime_uses_original_scope(self):
        from msgx import yaml_config
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
        try:
            import settings_api
        finally:
            sys.path.pop(0)
        folder = Path(self.tmp.name)
        ctx = SimpleNamespace(root=folder, base_cfg=self.cfg, prefs_file=folder/"prefs.yaml",
                              prefs_lock=RLock(), reload_config=lambda: None)
        profile = {**api_settings.DEFAULTS, "account_label":"项目乙"}
        ctx.base_cfg = {**self.cfg, "api_profiles": {**self.cfg.get("api_profiles", {}), "openai":self.cfg["api"], "team_b":profile}}
        source = folder/"portable.yaml"
        vault = {"openai":KEY, "team_b":KEY+"second"}
        def key_for(url, *, profile_id=""):
            return vault.get(profile_id, "")
        with patch.object(credentials, "read", side_effect=key_for), patch.dict(os.environ, {prefs.ENV_PREFS: str(ctx.prefs_file)}):
            settings_api.handle(ctx, "settings.api.export", {"path":source, "id":"team_b", "profile":profile})
            with patch.object(credentials, "read", side_effect=AssertionError("解析文件不应查询凭据")):
                draft = settings_api.handle(ctx, "settings.api.import", {"path":source})
            self.assertFalse(ctx.prefs_file.exists())
            settings_api.handle(ctx, "settings.profile.restore", draft)
            self.assertEqual(prefs.load_raw(ctx.prefs_file)["active_api_profile"], "team_b")
            self.assertEqual(self.llm.snapshot().key, vault["team_b"])
            self.assertNotIn(KEY, ctx.prefs_file.read_text(encoding="utf-8"))
            settings_api.handle(ctx, "settings.profile.select", {"id":"openai"})
            vault["team_b"] += "-rotated"
            with self.assertRaisesRegex(ValueError, "指纹"):
                settings_api.handle(ctx, "settings.profile.restore", draft)
            self.assertEqual(self.llm.snapshot().key, vault["openai"])
            source.write_text(yaml_config.dumps(profile), encoding="utf-8")
            legacy = settings_api.handle(ctx, "settings.api.import", {"path":source})
            settings_api.handle(ctx, "settings.profile.restore", legacy)
            self.assertFalse(self.llm.snapshot().available)

    async def test_invalid_key_is_attributed_and_only_unchanged_credential_is_blocked(self):
        self.cfg.update(active_api_profile="team_a", api_profiles={"team_a":self.cfg["api"], "team_b":self.cfg["api"]})
        self.cfg["api"]["account_label"] = "个人账户"
        self.cfg["media"]["image_api_profile"] = "team_b"
        vault = {"team_a":KEY, "team_b":KEY+"image"}
        denied = Response({"error":{"code":"invalid_api_key", "message":"private " + KEY}}, status=401)
        denied.headers["x-request-id"] = "req_fixture"
        session = Mock()
        session.post.side_effect = [denied, Response(self.response()), Response(self.response())]
        with patch.object(credentials, "read", side_effect=lambda url, profile_id="": vault[profile_id]), \
                patch.object(self.llm, "session", AsyncMock(return_value=session)), patch.dict(os.environ, {prefs.ENV_PREFS:""}):
            with self.assertRaises(APIRequestRejected) as error:
                await self.llm.snapshot().chat("summary", "text", require_complete=True)
            self.assertIn("team_a", str(error.exception))
            self.assertIn("个人账户", str(error.exception))
            self.assertIn("invalid_api_key", str(error.exception))
            self.assertNotIn(KEY, str(error.exception))
            bad = self.llm.snapshot()
            self.assertFalse(bad.available)
            with self.assertRaises(CredentialNotSubmitted):
                await bad.chat("summary", "second", require_complete=True)
            self.assertEqual(session.post.call_count, 1)
            rows = self.store.api_usage_details()["items"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["request_id"], "req_fixture")
            image = self.llm.snapshot("image")
            self.assertTrue(image.available)
            await image.chat("image", "text", require_complete=True)
            self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"], "Bearer "+vault["team_b"])
            vault["team_a"] = KEY+"fixed"
            self.assertEqual(await bad.chat("summary", "retry", require_complete=True), "完整摘要")
            self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"], "Bearer "+vault["team_a"])
            self.assertFalse(self.llm.snapshot().authentication_issue)
            self.assertEqual(session.post.call_count, 3)

    async def test_stream_disconnect_does_not_repeat_billable_request(self):
        class Broken(Response):
            @property
            def content(self):
                async def chunks():
                    yield b'data: {"type":"response.created"}\n'
                    yield b'\n'
                    raise aiohttp.ClientPayloadError(KEY)
                return chunks()
        session = Mock()
        session.post.return_value = Broken([], stream=True)
        with patch.object(self.llm, "session", AsyncMock(return_value=session)):
            with self.assertRaisesRegex(RuntimeError, "未自动重发") as error:
                await self.llm.chat("x", "y")
        self.assertEqual(session.post.call_count, 1)
        self.assertNotIn(KEY, str(error.exception))

    async def test_no_cross_provider_billing_or_old_price_backfill(self):
        pipe = Pipeline(self.cfg)
        try:
            with patch("msgx.billing_coordinator.billing.fetch_balance", AsyncMock()) as balance, \
                    patch("msgx.billing_coordinator.billing.fetch_platform_cost", AsyncMock()) as platform:
                result = await pipe.billing_snapshot()
            balance.assert_not_called()
            platform.assert_not_called()
            self.assertEqual(result["source"], "estimate")
            self.assertFalse(result["balance"]["ok"])
            self.assertEqual(self.llm.backfill_legacy_cost(), 0)
        finally:
            await pipe.stop()

    async def test_settings_persist_without_key_and_bind_full_endpoint(self):
        path = Path(self.tmp.name) / "prefs.yaml"
        prefs.save({"api": api_settings.DEFAULTS}, path)
        loaded = prefs.apply_to_config(copy.deepcopy(DEFAULTS), prefs.load(path))
        self.assertEqual(loaded["llm"]["model"], "gpt-6-luna")
        self.assertEqual(api_key(loaded), KEY)
        self.assertNotIn(KEY, path.read_text())
        with self.assertRaises(ValueError):
            prefs.save({"api": {"api_key": KEY}}, path)
        for url in ("http://api.openai.com/v1", "https://user:pass@api.openai.com/v1",
                    "https://api.openai.com/v1?key=secret", "https://api.openai.com/sk-secret"):
            with self.assertRaises(ValueError):
                api_settings.endpoint(url)
        self.assertEqual(credentials._target("https://API.OPENAI.COM:443/v1/"), credentials._target("https://api.openai.com/v1"))
        self.assertNotEqual(credentials._target("https://api.openai.com/v1"), credentials._target("https://example.invalid/v1"))
        self.assertNotEqual(credentials._target("https://api.openai.com/v1"), credentials._target("https://api.openai.com/other"))

    async def test_long_context_pricing_and_editable_limits(self):
        self.assertEqual(model_limits(self.cfg), (1050000, 128000))
        self.assertAlmostEqual(self.llm.cost_cny(300000, 1000, 100000),
                               (200000*.1*2 + 100000*.01*2 + 1000*.5*1.5)/1000000*7)
        custom = api_settings.validate({"model": "future-model", "context_tokens": 50000,
                                       "max_output_tokens": 5000, "long_context_threshold": 0})
        self.assertEqual(model_limits(api_settings.apply(self.cfg, custom)), (50000, 5000))

    async def test_log_filter_redacts_key_header_and_exception(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(security.SecretFilter())
        logger = logging.getLogger("msgx.test.security")
        logger.addHandler(handler)
        try:
            try:
                raise RuntimeError(KEY)
            except RuntimeError:
                logger.exception("Authorization: Bearer %s", KEY)
            self.assertNotIn(KEY, stream.getvalue())
        finally:
            logger.removeHandler(handler)

    async def test_profiles_switch_requests_without_changing_inflight_usage(self):
        path = Path(self.tmp.name) / "profiles.yaml"
        profiles, _ = api_settings.catalog({}, {})
        def select(active):
            prefs.save({"api_profiles": profiles, "active_api_profile": active}, path)
        select("openai")
        ready, release = asyncio.Event(), asyncio.Event()
        class Delayed(Response):
            async def __aenter__(self):
                ready.set()
                await release.wait()
                return self
        session = Mock()
        ds_response = self.response()
        ds_response["output"][1]["content"][0]["text"] = "DeepSeek 摘要"
        session.post.side_effect = [Delayed(self.response()), Response(ds_response)]
        def key_for(url, *, profile_id=""):
            return KEY + "-" + profile_id
        with patch.dict(os.environ, {prefs.ENV_PREFS: str(path)}), \
                patch.object(credentials, "read", side_effect=key_for), \
                patch.object(self.llm, "session", AsyncMock(return_value=session)):
            old = self.llm.snapshot()
            task = asyncio.create_task(old.chat("x", "y", purpose="摘要总结", require_complete=True))
            await asyncio.wait_for(ready.wait(), 2)
            select("deepseek")
            new = self.llm.snapshot()
            self.assertEqual(await new.chat("x", "y", purpose="摘要总结", require_complete=True), "DeepSeek 摘要")
            release.set()
            self.assertEqual(await task, "完整摘要")
            select("openai")
            self.assertEqual(self.llm.snapshot().cfg["api"], profiles["openai"])
        first, second = session.post.call_args_list
        self.assertEqual(first.args[0], "https://api.openai.com/v1/responses")
        self.assertEqual(second.args[0], "https://api.deepseek.com/responses")
        self.assertNotEqual(first.kwargs["headers"]["Authorization"], second.kwargs["headers"]["Authorization"])
        self.assertEqual(json.loads(second.kwargs["data"])["model"], "deepseek-flash")
        rows = self.store.api_usage_details(active_only=True)
        self.assertEqual({r["provider"] for r in rows["groups"]}, {"OpenAI 官方", "DeepSeek"})
        for row in rows["items"]:
            client = old if row["provider"] == "OpenAI 官方" else new
            self.assertAlmostEqual(row["cost_cny"], client.cost_cny(row["in_tokens"], row["out_tokens"],
                                   row["cache_hit_tokens"], ts=row["ts"]))
        self.assertNotIn(KEY, path.read_text())

    async def test_summary_pins_profile_and_keeps_single_job_lock(self):
        path = Path(self.tmp.name) / "profiles.yaml"
        profiles, _ = api_settings.catalog({}, {})
        prefs.save({"api_profiles": profiles, "active_api_profile": "openai"}, path)
        summary = Summarizer(self.cfg, self.store, self.llm)
        ready, release = asyncio.Event(), asyncio.Event()
        used = []
        async def fake_run(worker, *args):
            used.append(worker.cfg["api"]["model"])
            ready.set()
            await release.wait()
            used.append(worker.cfg["api"]["model"])
            return {"content": "完成"}
        period = ("daily", date(2026, 8, 3), date(2026, 8, 4))  # 通过当前调度入口验证配置快照和互斥。
        with patch.dict(os.environ, {prefs.ENV_PREFS: str(path)}), patch.object(Summarizer, "_run_period", fake_run):
            task = asyncio.create_task(summary.run_period(*period))
            await asyncio.wait_for(ready.wait(), 2)
            prefs.save({"api_profiles": profiles, "active_api_profile": "deepseek"}, path)
            with self.assertRaisesRegex(RuntimeError, "已有摘要"):
                await summary.run_period(*period)
            release.set()
            await task
            await summary.run_period(*period)
        self.assertEqual(used, ["gpt-6-luna", "gpt-6-luna", "deepseek-flash", "deepseek-flash"])
        self.assertEqual(summary.progress["state"], "done")

    async def test_period_summary_reserves_reasoning_space_for_each_api_profile(self):
        folder = Path(self.tmp.name)
        start, end = date(2026, 8, 3), date(2026, 8, 4)
        stamp = Summarizer._day_bounds(start)[0]
        self.store.conn.execute("INSERT INTO messages(group_id,msg_id,ts,text) VALUES('g','1',?,'有效消息')", (stamp,))
        self.store.conn.commit()
        profiles, _ = api_settings.catalog({}, {})
        cases = [
            ({**profiles["openai"], "reasoning": "max"}, 36776),
            ({**profiles["deepseek"], "reasoning": "medium"}, 36776),
            ({**profiles["openai"], "model": "custom-model", "base_url": "https://custom.invalid/v1",
              "reasoning": "high", "context_tokens": 20000, "max_output_tokens": 19000}, None),
            ({**profiles["deepseek"], "reasoning": "none"}, 11776),
        ]
        for profile, expected in cases:
            with self.subTest(model=profile["model"], effort=profile["reasoning"]):
                # 每个档案都走完整日报生成，避免复用前一个档案的成稿。
                self.store.conn.execute("DELETE FROM summaries")
                self.store.conn.commit()
                cfg = api_settings.apply(self.cfg, profile)
                cfg["app"] = {**cfg["app"], "report_dir": str(folder / "reports")}
                cfg["summary"] = {**cfg["summary"], "target_chars": 3500}
                llm = LLM(cfg, self.store)
                llm.configure(KEY)
                session = Mock()
                session.post.return_value = Response({**self.response(), "id": "resp_budget_test"})
                with patch.object(llm, "session", AsyncMock(return_value=session)), patch.dict(os.environ, {prefs.ENV_PREFS: ""}):
                    report = await Summarizer(cfg, self.store, llm).run_period("daily", start, end)
                self.assertEqual(report["content"], "完整摘要")
                session.post.assert_called_once()
                args, options = session.post.call_args
                self.assertEqual(args[0], profile["base_url"] + "/responses")
                body = json.loads(options["data"])
                self.assertEqual(body["reasoning"], {"effort": profile["reasoning"]})
                if expected is None:
                    self.assertGreater(body["max_output_tokens"], 11776)
                    self.assertLess(body["max_output_tokens"], 17951)
                else:
                    self.assertEqual(body["max_output_tokens"], expected)
                if profile["base_url"] == api_settings.DEFAULTS["base_url"]:
                    self.assertTrue(body["background"])
                    self.assertEqual(body["service_tier"], "flex")
                else:
                    self.assertTrue(body["stream"])
                    self.assertNotIn("background", body)
                    self.assertNotIn("service_tier", body)

    async def test_catalog_migrates_single_settings_and_isolates_same_address_keys(self):
        profiles, active = api_settings.catalog({}, {"api": {**api_settings.DEFAULTS, "model": "existing-model"}})
        self.assertEqual(active, "openai")
        self.assertEqual(profiles["openai"]["model"], "existing-model")
        self.assertEqual(profiles["deepseek"]["currency"], "CNY")
        self.assertEqual(profiles["deepseek"]["peak_multiplier"], 2)
        url = profiles["openai"]["base_url"]
        self.assertEqual(credentials._target(url), credentials._target(url, "openai"))
        self.assertNotEqual(credentials._target(url, "openai"), credentials._target(url, "custom_1"))
        with self.assertRaises(ValueError):
            api_settings.catalog({}, {"api_profiles": {"deepseek": {"api_key": KEY}}})
        with self.assertRaises(ValueError):
            api_settings.catalog({}, {"active_api_profile": "missing"})
        ds = LLM(api_settings.apply(self.cfg, profiles["deepseek"]), self.store)
        self.assertAlmostEqual(ds.cost_cny(1000, 100, peak=True), 2 * ds.cost_cny(1000, 100, peak=False))

    async def test_deleted_profiles_are_not_resurrected_by_defaults_or_shared_config(self):
        profiles, _ = api_settings.catalog({}, {})
        shared = {"api_profiles": {**profiles, "retired": dict(profiles["openai"])}}
        data = {"api_profiles": {"openai": profiles["openai"]}, "active_api_profile": "openai",
                "deleted_api_profiles": ["deepseek", "retired"]}
        path = Path(self.tmp.name) / "deleted.yaml"
        prefs.save(data, path)
        loaded, active = api_settings.catalog(shared, prefs.load_raw(path))
        self.assertEqual(list(loaded), ["openai"])
        self.assertEqual(active, "openai")
        only_deepseek, next_active = api_settings.catalog({"active_api_profile": "openai"}, {
            "deleted_api_profiles": ["openai"]})
        self.assertEqual(list(only_deepseek), ["deepseek"])
        self.assertEqual(next_active, "deepseek")
        for removed in ("openai", [None], ["not-a-profile"]):
            with self.assertRaises(ValueError):
                api_settings.catalog({}, {"deleted_api_profiles": removed})
        with self.assertRaises(ValueError):
            api_settings.catalog({}, {"deleted_api_profiles": ["openai", "deepseek"]})

    async def test_credential_locator_does_not_read_or_write_secrets(self):
        url = "https://api.example.invalid/v1"
        with patch.object(credentials, "_api", side_effect=AssertionError("locator must not touch credential storage")):
            target = credentials.target_name(url, "custom_1")
        self.assertEqual(target, credentials._target(url, "custom_1"))
        self.assertTrue(target.startswith("msgx/api/"))
        self.assertNotIn(KEY, target)

    async def test_public_chat_profiles_migrate_to_responses_without_mutating_input_or_credentials(self):
        legacy = {**api_settings.DEFAULTS, "protocol": "chat_completions"}
        old = copy.deepcopy(legacy)
        profiles, _ = api_settings.catalog({}, {"api_profiles": {"openai": legacy}})
        self.assertEqual(legacy, old)
        self.assertTrue(all(profile["protocol"] == "responses" for profile in profiles.values()))
        self.assertEqual(credentials.target_name(legacy["base_url"], "openai"),
                         credentials.target_name(profiles["openai"]["base_url"], "openai"))
        path = Path(self.tmp.name) / "migration.yaml"
        prefs.save({"api_profiles": {"openai": legacy}}, path)
        self.assertEqual(prefs.load_raw(path)["api_profiles"]["openai"]["protocol"], "responses")


@unittest.skipUnless(os.environ.get("MSGX_TEST_CREDENTIALS") == "1", "仅显式启用时测试 Windows 虚构凭据")
class NativeCredentialTests(unittest.TestCase):
    def test_native_roundtrip_delete_and_endpoint_isolation(self):
        url = "https://msgx-credential-test.invalid/" + uuid.uuid4().hex
        try:
            self.assertEqual(credentials.read(url), "")
            credentials.save(url, KEY)
            self.assertEqual(credentials.read(url), KEY)
            self.assertEqual(credentials.read(url + "/different"), "")
            credentials.save(url, KEY + "-second", profile_id="custom_1")
            self.assertEqual(credentials.read(url, profile_id="custom_1"), KEY + "-second")
            credentials.delete(url)
            self.assertEqual(credentials.read(url), "")
            self.assertEqual(credentials.read(url, profile_id="custom_1"), KEY + "-second")
        finally:
            credentials.delete(url)
            credentials.delete(url, profile_id="custom_1")


if __name__ == "__main__":
    unittest.main()
