"""图片下载校验的单元测试。

不联网：只测「这段字节到底是不是一张能被解码的完整图片」这个判断本身。
半张图是 OCR 报 `image file is truncated`、多模态接口报 `unsupported image`
的共同根因，必须在落盘前拦掉。
"""
from __future__ import annotations

import sys
import json
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ / "src"))

from msgx.media import _decodable, _sniff_ext  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def png(color: str = "red") -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, "PNG")
    return buf.getvalue()


print("=== 完整性判断 _decodable ===")
good = png()
check("完整 PNG 可解码", _decodable(good), f"{len(good)} 字节")
check("截断的 PNG 不可解码", not _decodable(good[: len(good) // 2]))
check("只留文件头不可解码", not _decodable(good[:32]))
check("随机字节不可解码", not _decodable(b"\x01\x02\x03\x04" * 16))
check("空数据不可解码", not _decodable(b""))

print("\n=== 格式嗅探 _sniff_ext（不信任扩展名）===")
check("PNG 头 → .png", _sniff_ext(good) == ".png")
check("GIF 头 → .gif", _sniff_ext(b"GIF89a" + b"\0" * 20) == ".gif")
check("JPEG 头 → .jpg", _sniff_ext(b"\xff\xd8\xff\xe0" + b"\0" * 20) == ".jpg")
check("WEBP 头 → .webp", _sniff_ext(b"RIFF\x00\x00\x00\x00WEBP" + b"\0" * 20) == ".webp")
check("未知内容回落到 .jpg", _sniff_ext(b"\x01\x02\x03\x04") == ".jpg")

# ---------- fetch_full：真实 HTTP 下载（本地 aiohttp 服务，不外联） ----------
print("\n=== fetch_full（真实 HTTP 下载）===")

import asyncio  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

from aiohttp import ClientSession, web  # noqa: E402

import aiohttp  # noqa: E402

from msgx.media import fetch_full  # noqa: E402


def make_app(data: bytes, chunk: int, drop: bool):
    async def handler(request):
        resp = web.StreamResponse()
        resp.content_length = len(data)  # 声明全长，模拟真实图床
        await resp.prepare(request)
        end = len(data) if not drop else len(data) // 2
        for i in range(0, end, chunk):
            await resp.write(data[i : i + chunk])
            await asyncio.sleep(0)  # 让出事件循环，强制分多次 TCP 发送
        if drop:
            # 模拟图床半途断流：必须硬切 socket。仅 return 的话 aiohttp 会
            # 让连接保持打开，客户端（无超时时）会永远等剩余字节。
            request.transport.abort()
            return resp
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_get("/img", handler)
    return app


async def run_fetch_tests() -> None:
    big = png("blue") * 200  # ~18KB：必须分多个 chunk，且 > 16384（旧 bug 的截断点）
    timeout = aiohttp.ClientTimeout(total=10)
    for label, drop in (("完整流", False), ("半途断流", True)):
        runner = web.AppRunner(make_app(big, 1000, drop))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with ClientSession(timeout=timeout) as s:
                try:
                    got = await fetch_full(s, f"http://127.0.0.1:{port}/img", 10 * 1024 * 1024)
                    err = None
                except Exception as e:  # noqa: BLE001
                    got, err = None, e
            if drop:
                check("半途断流报错（半张图不会当完整图返回）", got is None and err is not None)
            else:
                check("完整流整包读回", got == big, f"{len(got)} 字节")
        finally:
            await runner.cleanup()


asyncio.run(run_fetch_tests())

# ---------- requeue_failed_media：启动时挽回误判 failed 的图片 ----------
print("\n=== requeue_failed_media ===")

from msgx.store import Store  # noqa: E402
from msgx.models import Msg  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    st = Store(os.path.join(tmp, "t.db"))
    parent = st.insert_message(Msg(msg_id="m1", group_id="g1", ts=1,
                                   image_urls=["https://example.invalid/image"]))
    child_id = st.conn.execute("SELECT id FROM message_images WHERE message_row=?", (parent,)).fetchone()[0]
    st.set_image_result(child_id, media_state="failed")
    n = st.requeue_failed_media()
    row = st.conn.execute("SELECT media_state FROM messages WHERE msg_id='m1'").fetchone()
    check("failed 图片被重新入队", n == 1)
    check("父子状态恢复为 pending", row["media_state"] == "pending"
          and st.get_image(child_id)["media_state"] == "pending")
    check("重复调用不产生副作用", st.requeue_failed_media() == 0)
    st.close()

print("\n=== 旧消息图片迁移 ===")
with tempfile.TemporaryDirectory() as directory:
    db = Path(directory) / "legacy.db"
    store = Store(db)
    parent = store.insert_message(Msg(msg_id="legacy", group_id="g", ts=100,
                                      image_urls=["https://example.invalid/1", "https://example.invalid/2"]))
    store.set_media_result(parent, ocr_text="旧 OCR", vision_text="旧语义", media_path="saved.png",
                           state="done", vision_state="ok")
    store.conn.execute("DELETE FROM message_images")
    store.conn.execute("UPDATE messages SET include_vision=1 WHERE id=?", (parent,))
    store.conn.execute("PRAGMA user_version=703")
    store.conn.commit()
    store.close()
    store = Store(db)
    migrated = store.conn.execute("SELECT * FROM message_images WHERE message_row=? ORDER BY image_index",
                                  (parent,)).fetchall()
    check("旧版第一张结果保留、其余图片独立待 OCR", len(migrated) == 2
          and migrated[0]["ocr_text"] == "旧 OCR" and migrated[0]["vision_text"] == "旧语义"
          and migrated[0]["media_state"] == "done" and migrated[1]["media_state"] == "pending")
    check("升级时现有图片统一取消纳入、解析内容不删除", not store.get_message(parent)["include_vision"]
          and all(not image["include_vision"] for image in migrated)
          and store.get_message(parent)["vision_text"] == "旧语义")
    store.set_image_include(migrated[0]["id"], True)
    store.close()
    store = Store(db)
    check("迁移只执行一次，重新打开后保留手动勾选", store.get_image(migrated[0]["id"])["include_vision"] == 1)
    store.close()

print("\n=== 图片先 OCR、手动模型识别 ===")

from msgx.config import DEFAULTS  # noqa: E402
from msgx.media import MediaWorker  # noqa: E402
from msgx.models import parse_onebot_event  # noqa: E402
import copy  # noqa: E402


async def digest_reuse_tests():
    """真实本机 HTTP 下载不重读文件；file: 来源恰好读取一次计算 digest。"""
    from types import SimpleNamespace

    with tempfile.TemporaryDirectory() as directory:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["app"]["media_dir"] = str(Path(directory) / "media")
        store = Store(Path(directory) / "digest.db")
        worker = MediaWorker(cfg, store, SimpleNamespace())
        worker._ocr_sync = lambda path: "已有 OCR"
        data = png("green")
        local = Path(directory) / "source.png"
        local.write_bytes(data)
        runner = web.AppRunner(make_app(data, 20, False))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        original_read = Path.read_bytes
        try:
            for label, url, expected_reads in (("HTTP", f"http://127.0.0.1:{port}/img", 0),
                                                ("file", local.as_uri(), 1)):
                parent = store.insert_message(Msg(group_id="g", msg_id=label, ts=1, image_urls=[url]))
                child = store.pending_images()[0]
                with patch.object(Path, "read_bytes", autospec=True, side_effect=original_read) as read:
                    await worker._process_image(child)
                image = store.get_image(child["id"])
                check(f"{label} 下载和 OCR 去重不重复读文件", read.call_count == expected_reads,
                      f"实际文件读取 {read.call_count} 次")
                check(f"{label} 保存正确的 digest 和 OCR", image["media_hash"] == hashlib.sha256(data).hexdigest()[:32]
                      and image["ocr_text"] == "已有 OCR" and store.get_message(parent)["media_path"])
        finally:
            await worker.close()
            store.close()
            await runner.cleanup()


asyncio.run(digest_reuse_tests())

async def manual_image_tests():
    with tempfile.TemporaryDirectory() as directory:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["app"]["media_dir"] = str(Path(directory) / "media")
        store = Store(str(Path(directory) / "media.db"))
        image = Path(directory) / "source.png"
        image.write_bytes(png())

        class FakeLLM:
            vision_available = True
            def __init__(self):
                self.calls = []
                self.ready = asyncio.Event()
                self.release = asyncio.Event()
            async def describe_image(self, path, prompt, **kwargs):
                self.calls.append((path, prompt, kwargs))
                self.ready.set()
                await self.release.wait()
                return "图片中展示了错误日志", True

        llm = FakeLLM()
        worker = MediaWorker(cfg, store, llm)
        downloaded = []
        async def download(url):
            downloaded.append(url)
            from msgx.media import DownloadedImage
            return DownloadedImage(image, hashlib.sha256(image.read_bytes()).hexdigest()[:32])
        worker._download = download
        worker._ocr_sync = lambda path: "本地 OCR 文字"
        def insert(mid, text, filtered=False):
            return store.insert_message(Msg(msg_id=mid, group_id="g", text=text, ts=int(time.time()),
                                            image_urls=[image.as_uri()], msg_type="mixed"), filtered=filtered)
        def child(message_row):
            return store.conn.execute("SELECT * FROM message_images WHERE message_row=?", (message_row,)).fetchone()

        row_id = insert("filtered", "[图片]", filtered=True)
        check("过滤图片也进入 OCR 队列", [r["message_row"] for r in store.pending_images()] == [row_id])
        check("新图片父子默认均不纳入摘要", not store.get_message(row_id)["include_vision"]
              and not child(row_id)["include_vision"])
        await worker.process_pending()
        row = store.get_message(row_id)
        check("过滤图片保留文件和 OCR、默认无模型调用",
              row["media_state"] == "filtered" and row["media_path"] == str(image)
              and child(row_id)["ocr_text"] == "本地 OCR 文字" and row["vision_state"] == "skipped"
              and not llm.calls and not store.pending_images())
        store.set_image_include(child(row_id)["id"], True)
        included = store.messages_between_all(0, int(time.time()) + 1)
        check("过滤图片只勾选 OCR 就可进入摘要材料，不触发图片 API",
              any(r["id"] == row_id and r["summary_picture"] == "本地 OCR 文字" for r in included)
              and not llm.calls)
        store.set_image_include(child(row_id)["id"], False)

        task = asyncio.create_task(worker.manual_vision(child(row_id)["id"]))
        await llm.ready.wait()
        concurrent = await worker.manual_vision(child(row_id)["id"])
        llm.release.set()
        result = await task
        check("同图并发手动操作只提交一次模型请求", concurrent["state"] == "running"
              and result["state"] == "ok" and len(llm.calls) == 1)
        check("图片理解关联原消息", llm.calls[0][2] == {"source_ids": [row_id], "purpose": "图片理解"})
        check("手动识别不自动纳入摘要，OCR 和语义仍可查看", store.get_message(row_id)["media_state"] == "filtered"
              and child(row_id)["ocr_text"] == "本地 OCR 文字" and child(row_id)["vision_text"]
              and not store.get_message(row_id)["include_vision"])
        cached = await worker.manual_vision(child(row_id)["id"])
        check("已识别图片再次点击不重复收费", cached.get("cached") and len(llm.calls) == 1)

        duplicate = insert("duplicate", "另一条[图片]")
        await worker.process_pending()
        check("相同图片复用 OCR 但不自动复用语义", child(duplicate)["ocr_text"] == "本地 OCR 文字"
              and not child(duplicate)["vision_text"] and len(llm.calls) == 1)
        old = store.insert_message(Msg(msg_id="old", group_id="g", text="[图片]",
                                       image_urls=[image.as_uri()]), filtered=True)
        store.conn.execute("DELETE FROM message_images WHERE message_row=?", (old,))
        store.conn.execute("UPDATE messages SET image_urls='[]',has_media=0 WHERE id=?", (old,))
        store.conn.commit()
        check("旧版未保存链接的过滤图片不冒充可恢复", old not in [r["message_row"] for r in store.pending_images()])

        multi = store.insert_message(Msg(msg_id="multi", group_id="g", text="两张图[图片][图片]",
                                         ts=int(time.time()) + 1,
                                         image_urls=[image.as_uri(), image.as_uri()], msg_type="mixed"))
        check("一条消息两张图分别建立可操作记录",
              len(store.conn.execute("SELECT id FROM message_images WHERE message_row=?", (multi,)).fetchall()) == 2)
        await worker.process_pending()
        check("两张图分别保存 OCR 与路径且没有自动模型请求",
              all(r["ocr_text"] == "本地 OCR 文字" and r["media_path"] == str(image)
                  for r in store.conn.execute("SELECT * FROM message_images WHERE message_row=?", (multi,)))
              and len(llm.calls) == 1)

        from types import SimpleNamespace
        from msgx.onebot import build_app
        runner = web.AppRunner(build_app(cfg, SimpleNamespace(store=store, media=worker)))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        children = store.conn.execute("SELECT id FROM message_images WHERE message_row=? ORDER BY image_index",
                                      (multi,)).fetchall()
        second = children[1]["id"]
        store.insert_message(Msg(msg_id="new-text", group_id="g", text="较新的文字消息",
                                 ts=int(time.time()) + 2))
        try:
            async with ClientSession() as session:
                root = f"http://127.0.0.1:{port}"
                async with session.get(f"{root}/messages/recent?limit=2&images=1") as response:
                    items = (await response.json())["items"]
                check("仅看图片在服务端筛选后再取显示条数", response.status == 200
                      and len(items) == 2 and all(item["images"] for item in items)
                      and items[0]["id"] == multi)
                async with session.post(f"{root}/images/{second}/vision", json={}) as response:
                    result = await response.json()
                check("本地接口只识别指定的第二张图", response.status == 200 and result["state"] == "ok"
                      and len(llm.calls) == 2 and store.get_image(children[0]["id"])["vision_text"] == "")
                async with session.post(f"{root}/images/{second}/summary-include", json={"include": True}) as response:
                    result = await response.json()
                check("识别后可独立选择纳入摘要", response.status == 200 and result["include"]
                      and store.get_message(multi)["vision_text"])
                async with session.post(f"{root}/images/{second}/summary-include", json={"include": False}) as response:
                    result = await response.json()
                check("接口可独立排除已识别语义", response.status == 200 and not result["include"]
                      and not store.get_message(multi)["vision_text"] and store.get_image(second)["vision_text"])
                async with session.post(f"{root}/images/{second}/summary-include", json={"include": True},
                                        headers={"Origin": "https://example.invalid"}) as response:
                    check("网页跨域请求不能修改摘要开关", response.status == 403
                          and not store.get_image(second)["include_vision"])
        finally:
            await runner.cleanup()

        event = {"post_type": "message", "message_type": "group", "message_id": "mface",
                 "group_id": "g", "message": [{"type": "mface", "data": {"url": image.as_uri()}}]}
        check("有链接的表情包也能本地 OCR", parse_onebot_event(event, "123").image_urls == [image.as_uri()])
        await worker.close()
        store.close()

asyncio.run(manual_image_tests())

print("\n=== 多图清理保留共享文件 ===")
with tempfile.TemporaryDirectory() as directory:
    store = Store(Path(directory) / "prune.db")
    shared = Path(directory) / "shared.png"
    shared.write_bytes(png())
    now = int(time.time())
    old_id = store.insert_message(Msg(msg_id="old", group_id="g", ts=now - 10 * 86400,
                                      image_urls=["https://example.invalid/old"]))
    new_id = store.insert_message(Msg(msg_id="new", group_id="g", ts=now - 86400,
                                      image_urls=["https://example.invalid/new"]))
    for parent in (old_id, new_id):
        image_id = store.conn.execute("SELECT id FROM message_images WHERE message_row=?", (parent,)).fetchone()[0]
        store.set_image_result(image_id, media_path=str(shared), media_state="done")
    store.prune(7, 7)
    check("删除旧消息时清理子图片但保留仍引用的文件", store.get_message(old_id) is None
          and store.get_message(new_id) is not None and shared.exists()
          and not store.conn.execute("SELECT 1 FROM message_images WHERE message_row=?", (old_id,)).fetchone())
    store.prune(7, 0)
    check("媒体保留期结束时清理子图片路径与文件", not shared.exists()
          and not store.conn.execute("SELECT media_path FROM message_images WHERE message_row=?", (new_id,)).fetchone()[0])
    store.close()

print("\n=== 本地 OCR 线程限流配置 ===")
from msgx.media import OCR_INTER_THREADS, OCR_INTRA_THREADS, _build_ocr_engine, _load_ocr  # noqa: E402


def ocr_thread_cap_tests() -> None:
    import types

    # 模拟从其它启动环境继承的线程数，避免测试时预先加载真实的原生线程池。
    with patch.dict(sys.modules, {"rapidocr_onnxruntime": None, "rapidocr": None}):
        for inherited, expected in ((None, "2"), ("1", "1"), ("2", "2"), ("8", "2"), ("16", "2")):
            with patch.dict(os.environ):
                names = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS")
                for name in names:
                    if inherited is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = inherited
                _load_ocr()
                check(f"OCR 导入前限制继承线程数 {inherited} → {expected}",
                      all(os.environ.get(name) == expected for name in names))

    class FakeSessionOptions:
        def __init__(self):
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0
            self.entries: dict[str, str] = {}

        def add_session_config_entry(self, key: str, value: str) -> None:
            self.entries[key] = value

    fake_utils = types.ModuleType("rapidocr_onnxruntime.utils")
    fake_utils.SessionOptions = FakeSessionOptions
    fake_pkg = types.ModuleType("rapidocr_onnxruntime")
    fake_pkg.utils = fake_utils

    class FakeRapidOCR:
        def __init__(self):
            self.opt = fake_utils.SessionOptions()

    with patch.dict(sys.modules, {"rapidocr_onnxruntime": fake_pkg, "rapidocr_onnxruntime.utils": fake_utils}):
        engine = _build_ocr_engine(FakeRapidOCR, "rapidocr_onnxruntime")
        check("rapidocr_onnxruntime 会话限制线程数并关闭自旋忙等",
              engine.opt.intra_op_num_threads == OCR_INTRA_THREADS
              and engine.opt.inter_op_num_threads == OCR_INTER_THREADS
              and engine.opt.entries.get("session.intra_op.allow_spinning") == "0"
              and engine.opt.entries.get("session.inter_op.allow_spinning") == "0")
        check("构建完成后恢复原始 SessionOptions", fake_utils.SessionOptions is FakeSessionOptions)

        class BrokenRapidOCR:
            def __init__(self):
                raise RuntimeError("boom")

        failed = False
        try:
            _build_ocr_engine(BrokenRapidOCR, "rapidocr_onnxruntime")
        except RuntimeError:
            failed = True
        check("构建失败也恢复原始 SessionOptions", failed and fake_utils.SessionOptions is FakeSessionOptions)

        # 强制第一份构建先退出。如果替换范围交叠，第二份会拿到默认值并把旧包装遗留在模块内。
        first_inside, second_inside, first_done = Event(), Event(), Event()

        def first_factory():
            first_inside.set()
            second_inside.wait(0.5)
            return FakeRapidOCR()

        def second_factory():
            second_inside.set()
            if not first_done.wait(5):
                raise TimeoutError("首个构建未结束")
            return FakeRapidOCR()

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(_build_ocr_engine, first_factory, "rapidocr_onnxruntime")
            if not first_inside.wait(5):
                raise TimeoutError("未进入首个构建")
            other = fake_utils.SessionOptions()
            second = pool.submit(_build_ocr_engine, second_factory, "rapidocr_onnxruntime")
            try:
                first_engine = first.result(timeout=5)
            finally:
                first_done.set()
            second_engine = second.result(timeout=5)
        check("临时配置不影响其它线程独立创建的会话", other.intra_op_num_threads == 0 and not other.entries)
        check("并发构建均限流且完整恢复原始构造器",
              all(item.opt.intra_op_num_threads == OCR_INTRA_THREADS for item in (first_engine, second_engine))
              and fake_utils.SessionOptions is FakeSessionOptions)


def ocr_first_use_tests() -> None:
    # 同一工作器的第二次调用须等待首次初始化，不能把正在构建误判成没有 OCR。
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(2) as pool:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["app"]["media_dir"] = folder
        worker = MediaWorker(cfg, None, None)
        building, other_returned = Event(), Event()
        shared = object()

        def build(*_args):
            building.set()
            other_returned.wait(0.5)
            return shared

        def other_call():
            result = worker._get_ocr()
            other_returned.set()
            return result

        with patch("msgx.media._load_ocr", return_value=(object, "rapidocr_onnxruntime")), \
                patch("msgx.media._build_ocr_engine", side_effect=build) as create:
            first = pool.submit(worker._get_ocr)
            if not building.wait(5):
                raise TimeoutError("未进入工作器初始化")
            second = pool.submit(other_call)
            check("同一工作器并发首次调用共享就绪的 OCR 引擎",
                  first.result(timeout=5) is shared and second.result(timeout=5) is shared and create.call_count == 1)

        failed = MediaWorker(cfg, None, None)
        with patch("msgx.media._load_ocr", side_effect=OSError("模拟依赖加载失败")) as load:
            check("原生库加载失败只尝试一次，后续图片跳过 OCR",
                  failed._get_ocr() is None and failed._get_ocr() is None and load.call_count == 1)


ocr_thread_cap_tests()
ocr_first_use_tests()

if os.name == "nt":
    import subprocess
    code = (
        f"import ctypes, sys; sys.path.insert(0, {str(PROJ / 'src')!r}); from ctypes import wintypes; "
        "from msgx.main import _lower_service_priority; "
        "ok = _lower_service_priority(); "
        "k32 = ctypes.WinDLL('kernel32'); "
        "k32.GetCurrentProcess.restype = wintypes.HANDLE; "
        "k32.GetPriorityClass.argtypes = [wintypes.HANDLE]; "
        "k32.GetPriorityClass.restype = wintypes.DWORD; "
        "pri = k32.GetPriorityClass(k32.GetCurrentProcess()); "
        "sys.exit(0 if ok and pri == 0x4000 else 1)"
    )
    res = subprocess.run([sys.executable, "-s", "-c", code], check=False)
    check("Windows 后台服务进程可真实降至 BELOW_NORMAL_PRIORITY_CLASS", res.returncode == 0)

print()
if fails:
    print(f"存在 {len(fails)} 项失败: {fails}")
    raise SystemExit(1)
print("全部通过")
