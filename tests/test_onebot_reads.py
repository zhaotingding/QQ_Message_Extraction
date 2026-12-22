"""后台读取不阻塞接收、连接归属和停止任务；隔离数据库，不连接 QQ/模型。"""
import asyncio
import copy
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from msgx.config import DEFAULTS
from msgx.main import cmd_inject, cmd_run
from msgx.models import Msg
from msgx.onebot import _local_authorized, _read_store
from msgx.pipeline import Pipeline
from msgx.store import Store
from msgx import yaml_config


class ReadOwnershipTests(unittest.IsolatedAsyncioTestCase):
    def test_desktop_access_policy(self):
        def allowed(remote, headers, content_type, body=True):
            req = SimpleNamespace(remote=remote, headers=headers, content_type=content_type, query={},
                                  app={"cfg":{"onebot":{"access_token":"fixture"}}})
            return _local_authorized(req, require_json=body)
        auth = {"Authorization":"Bearer fixture"}
        self.assertTrue(allowed("127.0.0.1", auth, "application/json"))
        self.assertTrue(allowed("::1", auth, "", False))
        self.assertFalse(allowed("192.0.2.1", auth, "application/json"))
        self.assertFalse(allowed("127.0.0.1", {}, "application/json"))
        self.assertFalse(allowed("127.0.0.1", {**auth,"Origin":"null"}, "", False))
        self.assertFalse(allowed("127.0.0.1", auth, "text/plain"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)

    async def test_slow_read_leaves_event_loop_free_and_owns_its_connection(self):
        started, release = threading.Event(), threading.Event()
        main_thread = threading.get_ident()

        def query(reader):
            self.assertNotEqual(threading.get_ident(), main_thread)
            self.assertIsNot(reader.conn, self.store.conn)
            started.set()
            release.wait(2)
            return reader.stats()["messages"]

        task = asyncio.create_task(_read_store(self.store, query))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            self.assertEqual(await asyncio.wait_for(asyncio.sleep(0, result="响应"), .1), "响应")
            self.assertFalse(task.done())
        finally:
            release.set()
        self.assertEqual(await task, 0)
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    async def test_reader_cannot_write_or_run_migrations(self):
        before = self.store.conn.total_changes
        def query(reader):
            with self.assertRaises(sqlite3.OperationalError):
                reader.conn.execute("INSERT INTO groups(id,name) VALUES('x','禁止写入')")
            return reader.conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(await _read_store(self.store, query), self.store.conn.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual(self.store.conn.total_changes, before)

    async def test_protocol_group_refresh_is_cancelled_and_awaited_before_stop(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["app"].update(db_path=str(Path(self.temp.name) / "pipe.db"),
                          media_dir=str(Path(self.temp.name) / "media"),
                          report_dir=str(Path(self.temp.name) / "reports"))
        cfg["llm"]["enabled"] = False
        pipe = Pipeline(cfg)
        cancelled = asyncio.Event()
        async def refresh(connection=None):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        pipe._auto_refresh_names = refresh
        pipe.on_peer_connected()
        tasks = list(pipe._group_refresh_tasks)
        await asyncio.sleep(0)
        await pipe.stop()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(all(task.done() for task in tasks))
        self.assertFalse(pipe._group_refresh_tasks)

    def _receiver_config(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["app"].update(db_path=str(self.path), media_dir=str(self.path.parent / "media"),
                          report_dir=str(self.path.parent / "reports"))
        cfg["llm"]["enabled"] = False
        cfg["watchdog"]["enabled"] = False
        cfg["napcat"]["dir"] = str(self.path.parent / "offline")
        cfg["onebot"].update(host="127.0.0.1", ws_port=0, http_port=0)
        return cfg

    async def test_only_a_successfully_started_receiver_recovers_interrupted_work(self):
        cfg = self._receiver_config()
        self.store.start_topic("rag", "RAG", {"batch": {}})
        self.store.save_group_job({"kind": "broadcast", "id": "job", "created_at": 1, "state": "running",
                                   "groups": [{"group_id": "11", "state": "sending"}]})
        row = self.store.insert_message(Msg(group_id="11", msg_id="1", ts=1, image_urls=["fixture"]))
        with self.store.conn:
            self.store.conn.execute("UPDATE message_images SET media_state='done',auto_state='running' WHERE message_row=?", (row,))

        def states():
            image = self.store.conn.execute("SELECT auto_state FROM message_images WHERE message_row=?", (row,)).fetchone()
            return self.store.topic_work("rag")["state"], self.store.group_job("job")["groups"][0]["state"], image[0]

        running = ("running", "sending", "running")
        with patch("msgx.pipeline.api_key", return_value=""):
            with self.subTest(entry="离线命令"):
                await cmd_inject(cfg, "[]")
                self.assertEqual(states(), running)
            # 第一端口可用、第二端口冲突，也不能提前接管在途任务。
            with socket.create_server(("127.0.0.1", 0)) as occupied, self.subTest(entry="端口冲突"):
                cfg["onebot"]["http_port"] = occupied.getsockname()[1]
                with self.assertRaises(SystemExit) as error:
                    await cmd_run(cfg)
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(states(), running)
                self.assertIsNone(self.store.auto_daily_start())
            cfg["onebot"]["http_port"] = 0
            stop = self.path.with_suffix(".stop")
            stop.touch()
            await cmd_run(cfg, str(stop))
            self.assertEqual(states(), ("interrupted", "unknown", "unknown"))

    async def test_shutdown_drains_accepted_messages_through_the_normal_filters(self):
        cfg = self._receiver_config()
        cfg["napcat"]["account"] = "100"
        with patch("msgx.pipeline.api_key", return_value=""):
            pipe = Pipeline(cfg)
        event = {"post_type": "message", "message_type": "group", "self_id": 100,
                 "group_id": 11, "user_id": 22, "time": 123, "message": "正常消息"}
        try:
            await pipe.start()
            # 与停止按钮紧邻的一批消息，包含一次重复上报和其它账号的事件。
            for mid in (1, 2, 2, 3):
                self.assertTrue(await pipe.submit(dict(event, message_id=mid)))
            self.assertTrue(await pipe.submit(dict(event, self_id=200, message_id=4)))
        finally:
            await asyncio.wait_for(pipe.stop(), timeout=3)
        self.assertEqual([r["msg_id"] for r in self.store.conn.execute("SELECT msg_id FROM messages ORDER BY id")],
                         ["1", "2", "3"])
        self.assertFalse(await pipe.submit(dict(event, message_id=5)))

    def test_shared_config_has_no_machine_napcat_path_or_misplaced_keys(self):
        cfg = yaml_config.read(Path(__file__).resolve().parents[1] / "config.yaml")
        self.assertEqual(cfg["napcat"]["dir"], "")
        self.assertTrue({"dir", "log_file", "qq_path"} <= cfg["napcat"].keys())
        self.assertNotIn("hidden", cfg["napcat"])
        self.assertFalse({"dir", "hidden", "log_file", "qq_path"} & cfg["watchdog"].keys())

    def test_balance_day_and_hour_baseline_do_not_use_host_timezone(self):
        ts = int(datetime(2026, 10, 13, 16, 5, tzinfo=timezone.utc).timestamp())
        self.store.conn.execute("INSERT INTO messages(group_id,msg_id,ts,text) VALUES('g','m',?,'普通消息')", (ts,))
        self.store.conn.commit()
        with patch("msgx.usage_store.time.localtime", side_effect=AssertionError("不依赖系统时区")), \
                patch("msgx.message_store.time.time", return_value=ts):
            self.store.record_balance(ts, 10, 0, 0)
            self.assertEqual(self.store.balance_readings()[0]["day"], "2026-10-14")
            self.assertEqual(self.store.hour_baseline(0, days=1), 1)


if __name__ == "__main__":
    unittest.main()
