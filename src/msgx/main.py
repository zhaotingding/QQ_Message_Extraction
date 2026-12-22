from __future__ import annotations

import argparse
import asyncio
import errno
import faulthandler
import json
import logging
import os
import sys
from contextlib import suppress
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO

from .conda_runtime import require_environment
from .runtime_paths import FROZEN

if __name__ == "__main__":  # CLI 先拒绝错误环境，避免缺依赖掩盖实际启动原因。
    try:
        require_environment()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)

from aiohttp import web

from .config import abs_path, load
from .onebot import build_app
from .pipeline import Pipeline


class _ServiceLogHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # 日志目录失去写权限等情况不能中断收消息，也不向 stderr 回显原始记录。
        pass


def setup_logging(level: str, log_path: Path | None = None) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-16s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    from .security import SecretFilter
    for handler in logging.getLogger().handlers:
        handler.addFilter(SecretFilter())
    if log_path is None:
        return
    log_path = log_path.resolve()
    if any(isinstance(h, _ServiceLogHandler) and h.baseFilename == str(log_path)
           for h in logging.getLogger().handlers):
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = _ServiceLogHandler(
            log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8",
        )
    except OSError as exc:
        logging.getLogger("msgx").warning("服务日志无法写入（%s），继续运行", type(exc).__name__)
        return
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)-16s %(message)s", datefmt="%Y-%m-%d %H:%M:%S",
    ))
    handler.addFilter(SecretFilter())
    logging.getLogger().addHandler(handler)


def _lower_service_priority() -> bool:
    """将 Windows 后台常驻接收服务设为低于正常优先级，避免 OCR 突发抢占前台与桌面合成。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    log = logging.getLogger("msgx")
    if kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x00004000):  # BELOW_NORMAL_PRIORITY_CLASS
        log.info("接收服务进程优先级已设为 BelowNormal")
        return True
    # 降优先级失败不应中断消息接收，记录系统错误码供排查。
    log.warning("接收服务优先级设置失败（Windows 错误码 %d），沿用原优先级继续启动", ctypes.get_last_error())
    return False


def _open_service_fault_log(path: Path) -> TextIO | None:
    """致命错误直接写文件描述符；服务结束前必须保持该句柄打开。"""
    stream = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("a", encoding="utf-8")
        stream.write(f"\n{datetime.now():%Y-%m-%d %H:%M:%S} 服务致命错误诊断开始（PID {os.getpid()}）\n")
        stream.flush()
        faulthandler.enable(file=stream, all_threads=True)
        return stream
    except OSError as exc:
        if stream is not None:
            stream.close()
        logging.getLogger("msgx").warning("致命错误诊断无法写入（%s），继续运行", type(exc).__name__)
        return None


async def cmd_run(cfg: dict, stop_file: str | None = None) -> None:
    """启动常驻服务。

    stop_file 用于「协作退出」：界面点停止时只创建一个文件，由本进程在两次
    检查之间自行收尾退出。比直接 kill 安全 —— 不会打断正在写库或下载图片的动作。
    """
    # 同一份资料即使换了端口，也只能有一个接收服务。进程退出时系统自动释放锁。
    db = abs_path(cfg, "db_path").resolve()
    db.parent.mkdir(parents=True, exist_ok=True)
    with db.with_name(db.name + ".service.lock").open("a+b") as guard:
        try:
            if os.name == "nt":
                import msvcrt
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            logging.getLogger("msgx").error("启动失败：该消息库已有接收服务在运行，请先停止原服务或选择另一份资料")
            raise SystemExit(2) from exc
        await _serve(cfg, stop_file)


async def _start_listeners(runner: web.AppRunner, cfg: dict) -> None:
    log = logging.getLogger("msgx")
    host = cfg["onebot"]["host"]
    ws_port = int(cfg["onebot"]["ws_port"])
    http_port = int(cfg["onebot"]["http_port"])
    site_ws = web.TCPSite(runner, host, ws_port)
    site_http = web.TCPSite(runner, host, http_port)

    # 端口被占用是「已经有一个服务在跑」最常见的表现，而原始 OSError 栈对用户毫无意义
    # （实测用户看到「winerror 10048 通常每个套接字地址只允许使用一次」就卡住了）。
    for site, port, what in ((site_ws, ws_port, "反向 WS"), (site_http, http_port, "HTTP 上报")):
        try:
            await site.start()
        except OSError as exc:
            log.error("启动失败：%s 端口 %s 无法绑定 —— %s", what, port, exc.strerror or exc)
            log.error("  最常见的原因：**已经有一个服务实例在运行**。")
            log.error("  确认方法：浏览器打开 http://127.0.0.1:%s/health", http_port)
            log.error("           能返回 JSON 就说明服务已在运行，无需重复启动。")
            log.error("  若确实没有实例，用下面命令看谁占了端口：")
            log.error("           netstat -ano | findstr :%s", port)
            raise SystemExit(2) from exc


async def _serve(cfg: dict, stop_file: str | None) -> None:
    log = logging.getLogger("msgx")
    pipe = Pipeline(cfg)
    app = build_app(cfg, pipe)
    accepting = False

    @web.middleware
    async def ready_only(request, handler):
        # 两个端口共用同一组路由。启动未完成时不能从先绑定的端口接收操作。
        if not accepting:
            raise web.HTTPServiceUnavailable(text="接收服务正在启动或停止")
        return await handler(request)

    app.middlewares.append(ready_only)
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        await _start_listeners(runner, cfg)
        await pipe.start()
        accepting = True
        await _wait_for_stop(pipe, cfg, stop_file)
    finally:
        accepting = False
        # 先关反向 WS，否则 runner.cleanup 会一直等协议端断开。
        closed = await pipe.close_ws_conns()
        if closed:
            log.info("已关闭 %s 个协议端连接，开始收尾", closed)
        try:
            await asyncio.wait_for(runner.cleanup(), timeout=10)
        except asyncio.TimeoutError:
            log.warning("服务端清理超时（10s），继续退出")
        finally:
            try:
                await asyncio.wait_for(pipe.stop(), timeout=15)
            except asyncio.TimeoutError:
                log.warning("管道收尾超时（15s），继续退出")


async def _wait_for_stop(pipe: Pipeline, cfg: dict, stop_file: str | None) -> None:
    log = logging.getLogger("msgx")
    host = cfg["onebot"]["host"]
    ws_port = int(cfg["onebot"]["ws_port"])
    http_port = int(cfg["onebot"]["http_port"])
    log.info("=" * 62)
    log.info("消息萃取服务已启动")
    log.info("  NapCat 反向 WS  : ws://%s:%s/onebot/ws", host, ws_port)
    log.info("  OneBot HTTP 上报: http://%s:%s/onebot", host, http_port)
    log.info("  本地注入测试     : POST http://%s:%s/inject", host, http_port)
    log.info("  健康检查         : http://%s:%s/health", host, http_port)
    if not pipe.llm.available:
        log.warning("  未配置当前 API 的密钥 —— 当前仅接收和存储消息")
    log.info("=" * 62)

    if not stop_file:
        await asyncio.Event().wait()  # 命令行运行由 Ctrl+C 取消。
        return
    marker = Path(stop_file)
    log.info("停止信号文件: %s", marker)
    while not marker.exists():
        await asyncio.sleep(1)
    log.info("检测到停止信号，正在安全退出…")


async def cmd_inject(cfg: dict, payload: str) -> None:
    """把 OneBot 事件直接喂给管道（不经过 HTTP，便于离线调试）。"""
    pipe = Pipeline(cfg)
    try:
        data = json.loads(payload)
        events = data if isinstance(data, list) else [data]
        for ev in events:
            r = await pipe.handle_event(ev)
            print(json.dumps(r, ensure_ascii=False))
    finally:
        await pipe.stop()


async def cmd_stats(cfg: dict) -> None:
    pipe = Pipeline(cfg)
    try:
        # 先主动抓一次账单：命令行走不到后台刷新循环，不抓的话 health 里的
        # billing 永远是空的，用户会以为这功能没生效。
        snap = await pipe.billing_snapshot(refresh=True)
        print(json.dumps(pipe.health(), ensure_ascii=False, indent=2))

        _names = {"platform": "平台真实值", "balance_diff": "余额差值（真实）", "estimate": "本地估算"}
        print(
            f"\n花费：今日 ¥{float(snap.get('today_cny') or 0):.4f}"
            f"（{_names.get(str(snap.get('today_source') or snap.get('source')), '未知')}）· "
            f"累计 ¥{float(snap.get('total_cny') or 0):.4f}"
            f"（{_names.get(str(snap.get('total_source') or snap.get('source')), '未知')}）"
            + (f"（自 {snap['from_day']}）" if snap.get("from_day") else "")
        )
        bd = snap.get("balance_diff") or {}
        if bd:
            print(
                f"  余额差值法：读数 {int(bd.get('points') or 0)} 个"
                f"（分辨率 ¥{float(bd.get('resolution') or 0.01):.2f}）· "
                f"推算今日 ¥{float(bd.get('today_cny') or 0):.4f} / "
                f"累计 ¥{float(bd.get('total_cny') or 0):.4f}"
                + ("" if bd.get("enough") else "  ← 读数还不够两个，暂不能算差值")
            )
        if snap.get("platform_error"):
            print(f"  平台明细不可用的原因：{snap['platform_error']}")
        bal = snap.get("balance") or {}
        if bal.get("ok"):
            print(f"  账户余额：¥{float(bal.get('total') or 0):.4f} {bal.get('currency') or ''}")
        else:
            print(f"  账户余额：读取失败（{bal.get('error') or '不可用'}）")

        print("\n用量明细：")
        for r in pipe.store.usage_all()[:14]:
            print(
                f"  {r['day']}  调用 {r['calls']:>4}  输入 {r['in_tokens']:>8}"
                f"（命中 {r['cache_hit_tokens']:>7}）  输出 {r['out_tokens']:>7}  ¥{r['cost_cny']:.4f}"
            )
    finally:
        await pipe.stop()


async def cmd_prune(cfg: dict) -> None:
    pipe = Pipeline(cfg)
    try:
        r = pipe.store.prune(
            cfg["retention"]["keep_days_raw"], cfg["retention"]["keep_days_media"],
            media_dir=pipe.media.media_dir,
        )
        print(f"清理完成: {r}")
    finally:
        await pipe.stop()


def main(argv: list[str] | None = None) -> int:
    if not FROZEN:
        try:
            require_environment()  # 空 Conda 环境即使找到了全局 Python，也不能运行业务。
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    ap = argparse.ArgumentParser(prog="msgx", description="QQ 群消息萃取服务")
    ap.add_argument("-c", "--config", default=None, help="配置文件路径（默认 config.yaml）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # --stop-file 必须挂在 run 子命令上。挂在顶层的话，写成
    # `msgx run --stop-file x` 时该参数位于子命令之后，会由子命令的解析器处理
    # 而报 "unrecognized arguments"。
    p_run = sub.add_parser("run", help="启动常驻服务")
    p_run.add_argument(
        "--stop-file",
        default=None,
        help="该文件一旦出现，服务就安全退出。供图形界面点「停止服务」时使用",
    )
    gui = sub.add_parser("gui", help="打开 Electron 图形界面")
    gui.add_argument("--legacy-tk", action="store_true", help="打开供迁移对照的旧界面")

    p_inj = sub.add_parser("inject", help="直接向管道注入 OneBot 事件（调试用）")
    p_inj.add_argument("json", help="事件 JSON 字符串")

    sub.add_parser("stats", help="查看运行状态与用量")
    sub.add_parser("prune", help="按保留策略清理旧数据")

    args = ap.parse_args(argv)

    # 图形界面有自己的事件循环，不能塞进 asyncio.run
    if args.cmd == "gui":
        if args.legacy_tk:
            from .gui import main as legacy_main
            return legacy_main(args.config)
        from .electron_launcher import launch
        try:
            return launch(args.config)
        except (OSError, RuntimeError) as exc:
            print(f"界面启动失败：{exc}", file=sys.stderr)
            return 2

    try:
        cfg = load(args.config)
    except (OSError, ValueError) as exc:
        print(f"配置读取失败：{exc}", file=sys.stderr)
        return 2
    is_service = args.cmd == "run"
    setup_logging(cfg["app"]["log_level"],
                  abs_path(cfg, "db_path").parent / "logs/service.log" if is_service else None)

    coro = {
        "run": lambda: cmd_run(cfg, args.stop_file),
        "inject": lambda: cmd_inject(cfg, args.json),
        "stats": lambda: cmd_stats(cfg),
        "prune": lambda: cmd_prune(cfg),
    }[args.cmd]

    log = logging.getLogger("msgx")
    fault_log = None
    if is_service:
        _lower_service_priority()
        log.info("服务进程开始启动（PID %s）", os.getpid())
        fault_log = _open_service_fault_log(abs_path(cfg, "db_path").parent / "logs/service-fault.log")
    try:
        asyncio.run(coro())
    except KeyboardInterrupt:
        if is_service:
            log.info("服务收到终端中断，已退出（退出码 0）")
        return 0
    except SystemExit as exc:
        if is_service:
            log.error("服务进程退出（退出码 %s）", exc.code)
        raise
    except Exception:
        if not is_service:
            raise
        log.exception("服务进程异常退出（退出码 1）")
        return 1
    finally:
        if fault_log is not None:
            faulthandler.disable()
            fault_log.close()
    if is_service:
        log.info("服务进程已正常退出（退出码 0）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
