"""摘要、周期任务及后台响应记录；沿用 Store 的唯一连接，不另存任务材料。"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, time as day_time

from .time_rules import BEIJING


class SummaryStore:
    def prompt_source_reports(self, start: str | None, end: str) -> list[dict]:
        bounds = [datetime.combine(date.fromisoformat(day), day_time.min, BEIJING).timestamp()
                  for day in (start, end) if day is not None]
        lower = " AND window_start>=?" if start is not None else ""
        rows = self.conn.execute("SELECT id,window_start,window_end,content FROM summaries"
                                 f" WHERE kind='daily'{lower} AND window_end<=?"
                                 " AND window_end-window_start=86400 AND content<>''"
                                 " ORDER BY window_start DESC,id DESC", bounds)
        selected = {}  # 同一自然日只选最新成稿，不把旧版本或周月报当独立证据。
        for row in rows:
            day = datetime.fromtimestamp(row["window_start"], BEIJING).date().isoformat()
            if day not in selected:
                selected[day] = {"id": row["id"], "day": day, "content": row["content"]}
        return list(selected.values())

    def prompt_evolution_state(self) -> dict:
        row = self.conn.execute("SELECT * FROM summary_prompt_state WHERE id=1").fetchone()
        result = dict(row)
        result["prepared"] = json.loads(result["prepared"]) if result["prepared"] else None
        return result

    def update_prompt_evolution(self, **values) -> None:
        if set(values) - {"state", "attempted_at", "error", "active_version", "prepared"}:
            raise ValueError("提示词更新状态字段无效")
        if not values:
            return
        if isinstance(values.get("prepared"), dict):
            values["prepared"] = json.dumps(values["prepared"], ensure_ascii=False)
        self.conn.execute("UPDATE summary_prompt_state SET " + ",".join(f"{key}=?" for key in values) + " WHERE id=1", tuple(values.values()))
        self.conn.commit()

    def prompt_versions(self, limit: int = 20) -> list[dict]:
        rows = [dict(row) for row in self.conn.execute("SELECT * FROM summary_prompt_versions ORDER BY id DESC LIMIT ?",
                                                      (max(1, min(100, limit)),))]
        for row in rows:
            row["data"] = json.loads(row["data"])
            row["report_ids"] = json.loads(row["report_ids"])
        return rows

    def active_prompt_version(self) -> dict | None:
        row = self.conn.execute("SELECT v.* FROM summary_prompt_versions v JOIN summary_prompt_state s"
                                " ON s.active_version=v.id WHERE s.id=1").fetchone()
        if row is None:
            return None
        result = dict(row)
        result["data"] = json.loads(result["data"])
        result["report_ids"] = json.loads(result["report_ids"])
        return result

    def add_prompt_version(self, start: str, end: str, report_ids: list[int], data: dict, *, now: float) -> int:
        with self.conn:  # 成功版本与生效指针一起落盘，恢复不出现半份新规则。
            cur = self.conn.execute("INSERT INTO summary_prompt_versions(created_at,source_start,source_end,report_ids,data) VALUES(?,?,?,?,?)",
                                    (now, start, end, json.dumps(report_ids), json.dumps(data, ensure_ascii=False)))
            self.conn.execute("UPDATE summary_prompt_state SET active_version=? WHERE id=1", (cur.lastrowid,))
        return int(cur.lastrowid)

    def activate_prompt_version(self, version_id: int) -> None:
        if version_id and not self.conn.execute("SELECT 1 FROM summary_prompt_versions WHERE id=?", (version_id,)).fetchone():
            raise ValueError("找不到该提示词版本")
        self.update_prompt_evolution(active_version=version_id)

    def add_summary(
        self,
        group_id: str,
        window_start: int,
        window_end: int,
        msg_count: int,
        content: str,
        kind: str = "periodic",
        report_path: str = "",
        source_sig: str = "",
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO summaries(group_id, window_start, window_end, msg_count, kind,"
            " content, report_path, source_sig, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (group_id, window_start, window_end, msg_count, kind, content, report_path,
             source_sig, int(time.time())),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def recent_summaries(self, limit: int = 200) -> list:
        return list(
            self.conn.execute("SELECT * FROM summaries ORDER BY window_end DESC LIMIT ?", (limit,))
        )

    def report_history(self, kinds: tuple | list, limit: int = 50) -> list[dict]:
        """阅读页按覆盖窗口读取成稿及批注；不迁移数据库、不重新生成摘要。"""
        from .summary_review import reviews_for_contents

        if not kinds:
            return []
        items = [dict(row) for row in self.conn.execute(
            "SELECT id,window_start,window_end,kind,content,report_path,msg_count,created_at"
            f" FROM summaries WHERE kind IN ({','.join('?' for _ in kinds)})"
            " ORDER BY window_end DESC,window_start DESC,created_at DESC,id DESC LIMIT ?",
            (*kinds, limit))]
        reviews = reviews_for_contents(self.conn, [(i["id"], i["content"]) for i in items])
        for item in items:
            item["review"] = reviews[item["id"]]
        return items

    def summary_for_window(self, kind: str, start: int, end: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM summaries WHERE kind=? AND window_start=? AND window_end=?"
            " ORDER BY id DESC LIMIT 1", (kind, start, end),
        ).fetchone()

    def latest_summary_kind(self, kind: str, start: int | None = None) -> sqlite3.Row | None:
        if start is None:
            return self.conn.execute(
                "SELECT * FROM summaries WHERE kind=? ORDER BY window_start DESC,id DESC LIMIT 1",
                (kind,),
            ).fetchone()
        return self.conn.execute(
            "SELECT * FROM summaries WHERE kind=? AND window_start=? ORDER BY id DESC LIMIT 1",
            (kind, start),
        ).fetchone()

    def auto_daily_start(self) -> str | None:
        row = self.conn.execute("SELECT start_date FROM daily_schedule WHERE id=1").fetchone()
        return str(row[0]) if row else None

    def set_auto_daily_start(self, day: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO daily_schedule(id,start_date) VALUES(1,?)", (day,))
        self.conn.commit()

    def auto_period_start(self, kind: str) -> str | None:
        row = self.conn.execute("SELECT start_date FROM summary_schedule_baselines WHERE kind=?", (kind,)).fetchone()
        return str(row[0]) if row else None

    def set_auto_period_start(self, kind: str, day: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO summary_schedule_baselines(kind,start_date) VALUES(?,?)", (kind, day))
        self.conn.commit()

    def summary_job(self, kind: str, start: str, end: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM summary_jobs WHERE kind=? AND start_date=? AND end_date=?",
                                (kind, start, end)).fetchone()
        return dict(row) if row else None

    def save_summary_job(self, kind: str, start: str, end: str, state: str, *,
                         now: float, attempts: int | None = None, next_attempt_at: float = 0,
                         error: str = "", summary_id: int | None = None) -> None:
        self.conn.execute(
            "INSERT INTO summary_jobs(kind,start_date,end_date,state,attempts,next_attempt_at,error,summary_id,updated_at)"
            " VALUES(?,?,?,?,COALESCE(?,0),?,?,?,?) ON CONFLICT(kind,start_date,end_date) DO UPDATE SET"
            " state=excluded.state,attempts=COALESCE(?,summary_jobs.attempts),next_attempt_at=excluded.next_attempt_at,"
            " error=excluded.error,summary_id=excluded.summary_id,updated_at=excluded.updated_at",
            (kind, start, end, state, attempts, next_attempt_at, error, summary_id, now, attempts))
        self.conn.commit()

    def claim_summary_job(self, kind: str, start: str, end: str, now: float, *, resume: bool = False) -> bool:
        cur = self.conn.execute(
            "UPDATE summary_jobs SET state='running',attempts=attempts+?,updated_at=?"
            " WHERE kind=? AND start_date=? AND end_date=?"
            " AND state IN ('pending','retry','waiting') AND (attempts<3 OR ?=1) AND next_attempt_at<=?",
            (int(not resume), now, kind, start, end, int(resume), now))
        self.conn.commit()
        return cur.rowcount == 1

    def retry_summary_job(self, kind: str, start: str, end: str, revision: float, now: float, *, mode="retry") -> bool:
        """抢占同一版失败任务，把确认、旧请求的处置与入队作为一次事务。"""
        if mode not in ("retry", "retrieve", "regenerate"):
            raise ValueError("未知的摘要恢复操作")
        key = (kind, start, end)
        where = " WHERE kind=? AND start_date=? AND end_date=?"
        with self.conn:
            changed = self.conn.execute(
                "UPDATE summary_jobs SET state='pending',attempts=0,next_attempt_at=0,error='',updated_at=?"
                + where + " AND state='blocked' AND updated_at=?", (now, *key, revision))
            if not changed.rowcount:
                return False
            if mode == "regenerate":
                # 已核实的 404，或已持久化且记过账的服务端失败终态，可经单独确认替换。
                self._release_replacement_snapshot(key)
                archived = self.conn.execute(
                    "INSERT INTO summary_request_replacements"
                    "(kind,start_date,end_date,response_id,request_id,started_at,confirmed_at,profile_id,model,signature,metadata,prior_status,error_code)"
                    " SELECT kind,start_date,end_date,response_id,request_id,started_at,?,"
                    " json_extract(metadata,'$.active_api_profile'),json_extract(metadata,'$.api.model'),"
                    " json_extract(metadata,'$.signature'),metadata,coalesce(json_extract(nullif(result,''),'$.response_status'),'not_found'),"
                    " coalesce(json_extract(nullif(result,''),'$.response_error_code'),'') FROM summary_requests"
                    + where + " AND response_id<>'' AND ((lookup_missing=1 AND result='' AND accounted=0)"
                    " OR (accounted=1 AND json_extract(nullif(result,''),'$.response_status') IN ('failed','cancelled')))"
                    " AND json_type(metadata,'$.report_info.prepared.blocks')='array'", (now, *key))
                if not archived.rowcount:
                    raise ValueError("请先核对原响应状态和保存的材料，再确认重新生成")
                self.conn.execute("DELETE FROM summary_requests" + where, key)
            elif mode == "retrieve":
                retained = self.conn.execute("UPDATE summary_requests SET lookup_missing=0" + where
                                             + " AND response_id<>'' AND (result='' OR accounted=0)", key)
                if not retained.rowcount:
                    raise ValueError("原请求状态已变化，请刷新")
            else:
                # 旧客户端的普通补生成继续保留已接受、尚无结果的 ID。
                terminal = self.conn.execute("SELECT json_extract(nullif(result,''),'$.response_status'), accounted,"
                                             " response_id<>'' AND json_type(metadata,'$.report_info.prepared.blocks')='array' FROM summary_requests"
                                             + where, key).fetchone()
                if terminal and terminal[2] and terminal[0] in ("failed", "cancelled"):
                    if terminal[1]:
                        raise ValueError("服务端已结束这份请求，请单独确认使用原材料重新生成")
                    return True  # 已保存终态、尚未记账，此次只完成本地恢复。
                discarded = self.conn.execute("DELETE FROM summary_requests" + where +
                    " AND result<>'' AND json_extract(result,'$.choices[0].finish_reason')<>'stop'", key)
                if discarded.rowcount:
                    self._release_replacement_snapshot(key)  # 已知终态失败，沿用普通补报重新选择档案/输出预算。
                self.conn.execute("DELETE FROM summary_requests" + where + " AND response_id=''", key)
                self.conn.execute("UPDATE summary_requests SET lookup_missing=0" + where, key)
        return True

    def summary_jobs_in_state(self, *states: str) -> list[dict]:
        marks = ",".join("?" for _ in states)
        return [dict(row) for row in self.conn.execute(
            "SELECT j.*,CASE WHEN j.state IN ('pending','running','retry','blocked') AND r.response_id<>'' AND r.result='' THEN"
            " CASE WHEN j.state='blocked' AND r.lookup_missing=1 AND r.accounted=0 THEN 'missing' ELSE 'retrieve' END"
            " WHEN j.state='blocked' AND r.response_id<>'' AND r.accounted=1"
            " AND json_extract(nullif(r.result,''),'$.response_status') IN ('failed','cancelled')"
            " AND json_type(r.metadata,'$.report_info.prepared.blocks')='array' THEN 'terminal'"
            " WHEN j.state='blocked' AND r.response_id<>'' AND r.result<>'' AND r.accounted=0 THEN 'retrieve'"
            " ELSE 'retry' END AS recovery_action,"
            " CASE WHEN j.state='blocked' THEN json_extract(nullif(r.result,''),'$.response_status') END AS provider_status,"
            " CASE WHEN j.state='blocked' THEN json_extract(nullif(r.result,''),'$.response_error_code') END AS provider_code"
            " FROM summary_jobs j LEFT JOIN summary_requests r USING(kind,start_date,end_date)"
            f" WHERE j.state IN ({marks}) ORDER BY j.updated_at DESC", states)]

    def mark_response_missing(self, key, response_id):
        with self.conn:
            self.conn.execute("UPDATE summary_requests SET lookup_missing=1 WHERE kind=? AND start_date=? AND end_date=?"
                              " AND response_id=? AND result='' AND accounted=0"
                              " AND json_type(metadata,'$.report_info.prepared.blocks')='array'", (*key, response_id))

    def replacement_snapshot(self, key):
        """重新生成沿用原快照，包括已被清理的历史消息和分块恢复所需的完整材料。"""
        row = self.conn.execute(
            "SELECT metadata FROM summary_request_replacements WHERE kind=? AND start_date=? AND end_date=?"
            " AND metadata<>'' ORDER BY confirmed_at DESC LIMIT 1", key).fetchone()
        return json.loads(row[0]) if row else None

    def queued_frozen_periods(self, through):
        """旧请求和已单独确认的替换，即使早于当前调度基线也有待处理的材料。"""
        return self.conn.execute(
            "SELECT j.kind,j.start_date,j.end_date FROM summary_jobs j"
            " WHERE j.state IN ('pending','retry','waiting') AND j.end_date<=? AND ("
            " EXISTS(SELECT 1 FROM summary_requests r WHERE (r.kind,r.start_date,r.end_date)=(j.kind,j.start_date,j.end_date)"
            " AND r.response_id<>'') OR EXISTS(SELECT 1 FROM summary_request_replacements h WHERE"
            " (h.kind,h.start_date,h.end_date)=(j.kind,j.start_date,j.end_date) AND h.metadata<>''))", (through,))

    def latest_period_summary(self, kind: str):
        return self.conn.execute("SELECT * FROM summaries WHERE kind=? ORDER BY window_end DESC,id DESC LIMIT 1", (kind,)).fetchone()

    def summary_request(self, key: tuple) -> dict | None:
        row = self.conn.execute("SELECT * FROM summary_requests WHERE kind=? AND start_date=? AND end_date=?", key).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["metadata"] = json.loads(item["metadata"])
        item["result"] = json.loads(item["result"]) if item["result"] else None
        return item

    def start_summary_request(self, key: tuple, metadata: dict, started: float) -> None:
        self.conn.execute("INSERT INTO summary_requests(kind,start_date,end_date,started_at,metadata) VALUES(?,?,?,?,?)",
                          (*key, started, json.dumps(metadata, ensure_ascii=False)))
        self.conn.commit()

    def update_summary_request(self, key: tuple, *, response_id: str = "", request_id: str = "", result: dict | None = None,
                               submitted_tier: str = "") -> None:
        self.conn.execute("UPDATE summary_requests SET lookup_missing=0,response_id=CASE WHEN ?<>'' THEN ? ELSE response_id END,"
                          "request_id=CASE WHEN ?<>'' THEN ? ELSE request_id END,result=COALESCE(?,result),"
                          "metadata=CASE WHEN ?<>'' THEN json_set(metadata,'$.submitted_service_tier',?) ELSE metadata END"
                          " WHERE kind=? AND start_date=? AND end_date=?",
                          (response_id, response_id, request_id, request_id,
                           json.dumps(result, ensure_ascii=False) if result is not None else None,
                           submitted_tier, submitted_tier, *key))
        self.conn.commit()

    def _release_replacement_snapshot(self, key):
        self.conn.execute("UPDATE summary_request_replacements SET metadata='' WHERE kind=? AND start_date=? AND end_date=?"
                          " AND metadata<>''", key)

    def clear_summary_request(self, key: tuple, *, completed=False) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM summary_requests WHERE kind=? AND start_date=? AND end_date=?", key)
            if completed:
                self._release_replacement_snapshot(key)
