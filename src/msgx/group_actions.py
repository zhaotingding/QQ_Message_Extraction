"""群发与退群：预览固定范围、一次确认、逐群留痕；不自动重发外部操作。"""
from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from pathlib import Path

from . import security, yaml_config
from .protocol_session import ActionRejected


class GroupActions:
    def __init__(self, pipe, *, prefs_path=None, delay=30):
        self.pipe = pipe
        self.prefs_path = Path(prefs_path) if prefs_path else None
        self.delay = delay
        self.previews = {}
        self.task = None
        self.busy = False
        self.stop_wait = asyncio.Event()
        self.active_id = ""

    def _scope(self):
        account = str(self.pipe.target_account or "")
        watch = tuple(sorted(self.pipe.watch))
        if not account.isascii() or not account.isdigit() or account == "0":
            raise ValueError("请先保存明确的目标 QQ 账号并重启服务")
        if self.prefs_path:
            data = yaml_config.read(self.prefs_path)  # 损坏/丢失配置直接失败，不能退回默认全部群。
            if not isinstance(data, dict):
                raise ValueError("本地配置不可读取，操作已阻止")
            if "qq_account" not in data or not isinstance(data.get("groups"), list):
                raise ValueError("本地配置缺少账号或统计群字段，请在设置中保存后重新预览")
            saved_watch = tuple(sorted(str(gid) for gid in data["groups"]))
            if str(data["qq_account"]) != account or saved_watch != watch:
                raise ValueError("保存的账号或统计群已变化，请重启服务后重新预览")
        live = [ws for ws in self.pipe.ws_conns if not ws.closed]
        if len(live) != 1:
            raise ValueError("需要唯一且已连接的目标 QQ 协议连接，当前不能安全操作")
        return account, watch, live[0]

    def _check_scope(self, preview):
        account, watch, connection = self._scope()
        if (account, watch) != (preview["account"], preview["watch"]) or connection is not preview["connection"]:
            raise ValueError("账号、统计群或协议连接已变化，请重新预览")

    async def _members(self, connection, account):
        info = await self.pipe.call_action("get_login_info", {}, connection=connection)
        if str((info or {}).get("user_id", "")) != account:
            raise ValueError("实际登录账号与确认账号不一致，已阻止操作")
        rows = await self.pipe.call_action("get_group_list", {"no_cache": True}, connection=connection)
        if not isinstance(rows, list):
            raise ValueError("未取得有效的当前群列表")
        groups = {}
        for row in rows:
            gid = str(row.get("group_id", "")) if isinstance(row, dict) else ""
            if not gid.isascii() or not gid.isdigit() or int(gid) <= 0:
                raise ValueError("协议返回了无效群号，操作已阻止")
            groups[gid] = str(row.get("group_name") or "未命名群")
        return groups

    async def prepare(self, body: dict) -> dict:
        if self.busy:
            raise ValueError("已有群操作正在执行，请等待完成")
        kind = body.get("kind")
        if kind not in ("broadcast", "leave"):
            raise ValueError("未知群操作")
        account, watch, connection = self._scope()
        if body.get("account") != account or tuple(sorted(body.get("watch_groups", []))) != watch:
            raise ValueError("界面和后台的账号/统计群不一致，请保存并重启服务后再预览")
        members = await self._members(connection, account)
        text = body.get("text", "")
        if kind == "broadcast":
            if not watch:
                raise ValueError("未明确选择统计群，禁止群发。请在设置中选择并保存统计群，再重启服务")
            if not isinstance(text, str) or not text.strip() or len(text) > 10000:
                raise ValueError("请输入 1～10000 字的群发正文")
            ids = sorted(set(watch) & members.keys())
        else:
            gid = str(body.get("group_id", ""))
            if gid not in members or (watch and gid not in watch):
                raise ValueError("该群不属于当前账号的统计范围")
            await self._check_leave_role(gid, account, connection)
            ids, text = [gid], ""
        if not ids:
            raise ValueError("当前没有可发送的已统计群，未创建发送任务")
        token = secrets.token_urlsafe(24)
        preview = {"token": token, "kind": kind, "account": account, "watch": watch, "text": text,
                   "groups": [{"group_id": gid, "group_name": members[gid]} for gid in ids],
                   "excluded": sorted(set(watch)-members.keys()), "expires_at": time.time()+300,
                   "connection": connection}
        if kind == "broadcast":
            interval = body.get("interval_seconds", self.delay)
            if "interval_seconds" in body and (type(interval) is not int or not 1 <= interval <= 3600):
                raise ValueError("群发间隔须为 1～3600 的整数秒")
            preview["interval_seconds"] = interval
        if kind == "leave":
            preview["message_count"] = self.pipe.store.group_message_count(ids[0])
            preview["history_policy"] = "retain"
        self._check_scope(preview)
        self.previews = {token: preview}  # 新预览使旧确认失效，不累计可重放的发送草稿。
        return {key: value for key, value in preview.items() if key not in ("connection", "watch")}

    async def _check_leave_role(self, gid, account, connection):
        member = await self.pipe.call_action("get_group_member_info",
            {"group_id": int(gid), "user_id": int(account), "no_cache": True}, connection=connection)
        role = member.get("role") if isinstance(member, dict) else None
        if role == "owner":
            raise ValueError("当前账号是群主，请先在 QQ 转让群主后再退出")
        if role not in ("member", "admin"):
            raise ValueError("协议端未返回可核对的群成员身份，请检查连接后重试")

    async def _validate(self, preview):
        # 登录和群列表查询期间可能发生重连，返回后再核对一次预览绑定。
        self._check_scope(preview)
        members = await self._members(preview["connection"], preview["account"])
        self._check_scope(preview)
        # 只核对**本次真正要操作的群**：仍属于当前账号、且群名没变。
        # 界面勾选后接收群是预览名单的子集，这里逐个验证即可，不需要再对整份统计群做全等比较。
        for group in preview["groups"]:
            if members.get(group["group_id"]) != group["group_name"]:
                raise ValueError("接收群名单或群名已变化，已阻止操作，请重新预览")

    def _narrow(self, preview, groups):
        """按界面勾选收窄接收群：空选直接拒绝，绝不允许「没勾就全发」。"""
        if not isinstance(groups, (list, tuple, set)):
            raise ValueError("请先在确认窗口勾选接收群；未勾选任何群时不会发送")
        wanted = [str(gid) for gid in groups]
        if not wanted:
            raise ValueError("请至少勾选一个接收群；未创建发送任务")
        known = {group["group_id"] for group in preview["groups"]}
        unknown = [gid for gid in wanted if gid not in known]
        if unknown:
            raise ValueError("勾选的群不在预览范围内，请重新预览；不会发送")
        chosen = set(wanted)
        ordered = [group for group in preview["groups"] if group["group_id"] in chosen]
        if not ordered:
            raise ValueError("请至少勾选一个接收群；未创建发送任务")
        return ordered

    async def confirm(self, token: str, confirmed: bool, groups=None) -> dict:
        if confirmed is not True:
            raise ValueError("必须完成二次确认")
        preview = self.previews.pop(token, None)
        if not preview or preview["expires_at"] < time.time():
            raise ValueError("确认已过期或已使用，请重新预览；不会自动重发")
        if self.busy:
            raise ValueError("已有群操作正在执行")
        if preview["kind"] == "broadcast":
            preview["groups"] = self._narrow(preview, groups)  # 只保留勾选的群，逐群发送范围与确认一致
        self.busy = True
        try:
            await self._validate(preview)
            job = {"id": token, "kind": preview["kind"], "account": preview["account"], "text": preview["text"],
                   "created_at": time.time(), "state": "running", "note": "开始执行，逐群返回结果",
                   "groups": [{**group, "state": "pending"} for group in preview["groups"]]}
            self.pipe.store.save_group_job(job)
            self.active_id = token
            self.stop_wait.clear()
            self.task = asyncio.create_task(self._run(preview, job))
            return job
        except BaseException:
            self.busy = False
            raise

    def cancel(self, job_id):
        if job_id != self.active_id or not self.busy:
            raise ValueError("该操作已结束或不属于当前任务")
        self.stop_wait.set()  # 只停止未发群，已提交或已成功的消息不能视为撤回。

    @staticmethod
    def _summarize(kind: str, groups) -> tuple[str, str]:
        """把逐群结果压成一句结论：界面只显示计数，具体原因留在逐群表格里。"""
        if kind == "leave":
            state = groups[0]["state"]
            if state == "departed":
                return "completed", "已退出该群，历史消息已保留"
            if state == "unknown":
                return "stopped", "QQ 退群结果未确认，请同步群列表或在 QQ 核对；本程序不会自动重复退群"
            if state == "left":
                return "stopped", "QQ 已确认退出，本地标记待恢复，历史消息保留"
            return "stopped", "本次退群未完成，历史消息保留"
        ok = sum(group["state"] == "sent" for group in groups)
        failed = sum(group["state"] == "failed" for group in groups)
        unknown = sum(group["state"] == "unknown" for group in groups)
        skipped = len(groups) - ok - failed - unknown
        if ok == len(groups):
            return "completed", "群发完成，全部目标群已返回消息 ID"
        bits = [f"成功 {ok} 个"]
        for count, label in ((failed, "明确失败"), (unknown, "结果未知"), (skipped, "未发送")):
            if count:
                bits.append(f"{label} {count} 个")
        tail = "失败群不会自动重发，原因见下表" if kind == "broadcast" and failed else "逐群结果见下表"
        # 还有群没被尝试（被取消或中断）才算 stopped；全部尝试过但有失败是 partial。
        return ("stopped" if skipped else "partial"), f"共 {len(groups)} 个群：" + "，".join(bits) + f"；{tail}"

    async def _run(self, preview, job):
        blocked = self.pipe.media.blocked_groups
        reason = ""   # 整批被中断/取消时的一句话原因，拼在逐群计数之前
        fatal = False  # 连接断开、配置变化、结果未知：必须停止整批，不能继续猜
        try:
            for index, group in enumerate(job["groups"]):
                if self.stop_wait.is_set():
                    reason = "已停止后续群；已提交的消息不会撤回"
                    break
                await self._validate(preview)  # 每群发送前重新验证配置、身份和冻结名单。
                gid = group["group_id"]
                if preview["kind"] == "leave":
                    await self._check_leave_role(gid, preview["account"], preview["connection"])
                    self._check_scope(preview)  # 角色查询是退群提交前最后一次等待协议应答。
                if self.stop_wait.is_set():
                    reason = "已停止后续群；本次核对结束后未提交新消息"
                    break  # 用户可能在等待群列表响应期间取消，发送前必须再次检查。
                if preview["kind"] == "leave":
                    blocked.add(gid)
                    active_images = self.pipe.media._processing_images | self.pipe.media._vision_running
                    if active_images and self.pipe.store.conn.execute(
                            "SELECT 1 FROM message_images i JOIN messages m ON m.id=i.message_row WHERE m.group_id=?"
                            f" AND i.id IN ({','.join('?' for _ in active_images)}) LIMIT 1", (gid, *active_images)).fetchone():
                        raise ValueError("该群图片仍在处理，请完成后重新确认退群；本次未退群")
                group["state"] = "sending"
                self.pipe.store.save_group_job(job)  # 明确记录提交边界，未知结果不能当作失败重试。
                if preview["kind"] == "broadcast":
                    try:
                        data = await self.pipe.call_action("send_group_msg", {"group_id": int(gid),
                            "message": [{"type": "text", "data": {"text": preview["text"]}}]}, timeout=20, connection=preview["connection"])
                        if not isinstance(data, dict) or not data.get("message_id"):
                            raise RuntimeError("未取得消息 ID，发送结果未知，请在 QQ 中核对")
                    except ActionRejected as exc:
                        # 单个群被协议端明确拒绝（禁言／风控／EventChecker 失败等）只记这一群失败，
                        # 继续发后面的群；本群绝不重试，避免把一次群发变成刷屏。
                        group.update(state="failed", error=security.redact(str(exc)))
                    else:
                        group.update(state="sent", message_id=str(data["message_id"]))
                else:
                    await self.pipe.call_action("set_group_leave", {"group_id": int(gid), "is_dismiss": False}, timeout=20, connection=preview["connection"])
                    group.update(state="left", confirmed_at=time.time(), note="QQ 已确认退出，正在保存本地标记")
                    self.pipe.store.save_group_job(job)  # 标记落盘中断后只恢复本地步骤。
                    self.pipe.departed_groups[gid] = self.pipe.store.mark_group_departed(
                        preview["account"], gid, left_at=group["confirmed_at"], name=group["group_name"])
                    self.pipe.activity_revision = getattr(self.pipe, "activity_revision", 0)+1
                    group.update(state="departed", note="已退出，历史消息保留")
                self.pipe.store.save_group_job(job)
                if index+1 < len(job["groups"]):
                    # 仅在两次发送之间等待，停止操作可立即唤醒等待中的任务。
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.stop_wait.wait(), preview["interval_seconds"])
        except asyncio.CancelledError:
            reason, fatal = "服务关闭，未恢复或重发操作", True
        except Exception as exc:
            reason, fatal = security.redact(str(exc)), True
            if isinstance(exc, ActionRejected):
                for group in job["groups"]:
                    if group["state"] == "sending":
                        group.update(state="failed", error=reason)
        finally:
            for group in job["groups"]:
                if group["state"] == "sending":
                    group.update(state="unknown", error=reason or "结果未知")
                elif group["state"] == "pending":
                    group.update(state="not_sent", error=reason or "操作停止")
                blocked.discard(group["group_id"])
            state, note = self._summarize(preview["kind"], job["groups"])
            job["state"] = "stopped" if fatal else state
            job["note"] = f"{reason}；{note}" if reason else note
            try:
                self.pipe.store.save_group_job(job)
            finally:
                self.busy = False

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.pipe.store.recover_group_jobs()  # 任务尚未首次执行就被取消时也记录为中断。
