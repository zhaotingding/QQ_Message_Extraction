"""手动主题报的正文、已使用材料和进行中的修订，独立于周期调度。"""
import json
import time

TOPIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_reports (
    topic_key TEXT PRIMARY KEY, name TEXT NOT NULL, sections TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'ready',
    note TEXT NOT NULL DEFAULT '', pending TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS topic_editions (
    topic_key TEXT PRIMARY KEY, meta TEXT NOT NULL
);
"""


class TopicStore:
    def __init__(self, connection):
        self.conn = connection

    def _topic_metadata(self, key=None):
        # 离线读者也可以打开尚未由新版服务初始化的旧库。
        if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_editions'").fetchone():
            return {}
        query = "SELECT topic_key,meta FROM topic_editions"
        rows = self.conn.execute(query if key is None else query+" WHERE topic_key=?", () if key is None else (key,))
        return {r["topic_key"]: json.loads(r["meta"]) for r in rows}

    def topic_reports(self, *, with_sections=True):
        # 旧库在首次启动新版接收服务前仍可只读打开。
        if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_reports'").fetchone():
            return []
        columns = ("topic_key,name,revision,updated_at,state,note,pending<>'' AS has_pending,"
                   "CASE WHEN pending<>'' THEN json_extract(pending,'$.keywords') END AS work_keywords")
        if with_sections:
            columns += ",sections"
        rows = self.conn.execute("SELECT " + columns + " FROM topic_reports ORDER BY updated_at DESC,name")
        meta = self._topic_metadata()
        result = []
        for row in rows:
            item = dict(row)
            edition = meta.get(row["topic_key"], {})
            item["keywords"] = edition.get("keywords", [row["name"]])
            pending_words = item.pop("work_keywords")
            if pending_words:
                item["work_keywords"] = json.loads(pending_words)
            if with_sections:
                item.update(edition, sections=json.loads(row["sections"]))
            result.append(item)
        return result

    def topic_work(self, key):
        row = self.conn.execute("SELECT * FROM topic_reports WHERE topic_key=?", (key,)).fetchone()
        if row is None:
            return None
        return {**dict(row), **self._topic_metadata(key).get(key, {}), "sections": json.loads(row["sections"]), "sources": json.loads(row["sources"]),
                "pending": json.loads(row["pending"]) if row["pending"] else None}

    def start_topic(self, key, name, work, *, revision=None):
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO topic_reports(topic_key,name) VALUES(?,?)", (key, name))
            cur = self.conn.execute("UPDATE topic_reports SET pending=?,state='running',note='' WHERE topic_key=? AND pending='' "
                                    "AND (? IS NULL OR revision=?)", (json.dumps(work, ensure_ascii=False), key, revision, revision))
            if not cur.rowcount:
                raise ValueError("此主题已有待完成的更新")

    def topic_progress(self, key, work, state="running", note=""):
        with self.conn:
            self.conn.execute("UPDATE topic_reports SET pending=?,state=?,note=? WHERE topic_key=?",
                              (json.dumps(work, ensure_ascii=False), state, note, key))

    def _save_topic_meta(self, key, meta):
        self.conn.execute("INSERT INTO topic_editions(topic_key,meta) VALUES(?,?) "
                          "ON CONFLICT(topic_key) DO UPDATE SET meta=excluded.meta",
                          (key, json.dumps(meta, ensure_ascii=False)))

    def save_topic_keywords(self, key, name, keywords, revision):
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO topic_reports(topic_key,name) VALUES(?,?)", (key, name))
            cur = self.conn.execute("UPDATE topic_reports SET note='已保存匹配词' WHERE topic_key=? AND revision=? AND pending=''",
                                    (key, revision))
            if not cur.rowcount:
                raise ValueError("主题报状态已变化，请刷新后再保存匹配词")
            self._save_topic_meta(key, {**self._topic_metadata(key).get(key, {}), "keywords": keywords})

    def finish_topic(self, key, sections, sources, changed, *, meta=None):
        # 多批全部成功后才替换可读成稿；中途失败保留上次的完整正文。
        with self.conn:
            self.conn.execute("""UPDATE topic_reports SET sections=?,sources=?,pending='',state='ready',
                revision=revision+?,updated_at=CASE WHEN ? THEN ? ELSE updated_at END,note=? WHERE topic_key=?""",
                (json.dumps(sections, ensure_ascii=False), json.dumps(sources), int(changed), changed,
                 time.time(), "已更新主题报" if changed else "已读完新材料，没有新进展", key))
            if meta is not None:
                self._save_topic_meta(key, meta)
