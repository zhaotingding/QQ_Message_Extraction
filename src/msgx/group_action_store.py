"""按账号保存退群标记和群操作流水。历史消息与成员关系独立保存。"""
from __future__ import annotations

import json
import time


GROUP_ACTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS group_action_jobs (
  id TEXT PRIMARY KEY, created_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS group_departures (
  account TEXT NOT NULL, group_id TEXT NOT NULL, left_at REAL NOT NULL,
  PRIMARY KEY(account,group_id)
);
"""


class GroupActionStore:
    def save_group_job(self, job: dict) -> None:
        self.conn.execute("INSERT INTO group_action_jobs VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                          (job["id"], job["created_at"], json.dumps(job, ensure_ascii=False)))
        self.conn.commit()  # 每次外部提交之前落盘，重启后不重放未明请求。

    def group_job(self, job_id: str = "") -> dict | None:
        row = (self.conn.execute("SELECT payload FROM group_action_jobs WHERE id=?", (job_id,)).fetchone() if job_id
               else self.conn.execute("SELECT payload FROM group_action_jobs ORDER BY created_at DESC LIMIT 1").fetchone())
        return json.loads(row[0]) if row else None

    def recover_group_jobs(self) -> None:
        rows = list(self.conn.execute("SELECT payload FROM group_action_jobs"))
        for row in rows:
            job = json.loads(row[0])
            # QQ 已明确成功、但进程在落本地标记时中断。只补记状态，不再提交协议操作。
            leave = job["groups"][0] if job["kind"] == "leave" and job["groups"] else None
            needs_mark = leave and leave["state"] == "left" and leave.get("confirmed_at")
            if needs_mark:
                self.mark_group_departed(job["account"], leave["group_id"], left_at=leave["confirmed_at"], name=leave["group_name"])
                leave.update(state="departed", note="已退出，历史消息保留")
            if leave and leave["state"] == "departed" and (needs_mark or job["state"] == "running"):
                job.update(state="completed", note="已确认退出，本地历史消息保留")
                self.save_group_job(job)
                continue
            if job["state"] != "running":
                continue
            for item in job["groups"]:
                if item["state"] == "sending":
                    item.update(state="unknown", error="服务中断，结果未知；请在 QQ 中核对，未自动重发")
                elif item["state"] == "pending":
                    item.update(state="not_sent", error="服务中断，未发送")
            job.update(state="stopped", note="上次操作中断；保留逐群结果，不自动恢复发送")
            self.save_group_job(job)

    def departure_cutoffs(self, account: str) -> dict:
        return {row[0]: row[1] for row in self.conn.execute(
            "SELECT group_id,left_at FROM group_departures WHERE account=?", (account,))}

    def departure_cutoff(self, account: str, group_id: str) -> float:
        row = self.conn.execute("SELECT left_at FROM group_departures WHERE account=? AND group_id=?", (account, group_id)).fetchone()
        return row[0] if row else -1

    def group_message_count(self, group_id: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM messages WHERE group_id=?", (group_id,)).fetchone()[0]

    def _save_departure_cutoffs(self, account, group_ids, stamp):
        self.conn.executemany(
            "INSERT INTO group_departures(account,group_id,left_at) VALUES(?,?,?) ON CONFLICT(account,group_id) "
            "DO UPDATE SET left_at=MAX(left_at,excluded.left_at)", [(account, gid, stamp) for gid in group_ids])

    def mark_group_departed(self, account: str, group_id: str, *, left_at=None, name="") -> float:
        """确认退出后只改该账号的成员关系；消息、逐图资料和多账号接收凭据均原位保留。"""
        cutoff = time.time() if left_at is None else left_at
        with self.conn:
            self._save_departure_cutoffs(account, (group_id,), cutoff)
            snapshot = self.conn.execute("SELECT group_ids,updated_at FROM account_group_snapshots WHERE account=?", (account,)).fetchone()
            if snapshot and snapshot["updated_at"] > cutoff:
                return cutoff  # 修复历史操作流水时，较新的权威成员快照优先。
            if name:
                self._write_group(group_id, name, "")
            self.conn.execute("DELETE FROM group_accounts WHERE account=? AND group_id=?", (account, group_id))
            if snapshot:
                ids = [gid for gid in json.loads(snapshot[0]) if gid != group_id]
                self.conn.execute("UPDATE account_group_snapshots SET group_ids=?,updated_at=? WHERE account=?", (json.dumps(ids), cutoff, account))
        return cutoff
