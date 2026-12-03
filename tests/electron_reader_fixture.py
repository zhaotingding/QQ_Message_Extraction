"""为 Electron 摘要和用量验收准备明确隔离的新数据库。"""
import argparse
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from msgx.models import Msg
from msgx.store import Store
from msgx import newspaper
from msgx.summarize import md_to_html
from msgx.summary_review import content_hash, save_review
from msgx.time_rules import BEIJING


def seed(root: Path) -> dict:
    db = root / "data" / "msgx.db"
    now = int(time.time())
    text = "# 桌面验收摘要\n## 主题 🧪\n保留 **原有批注** 和正文标点。\n**后续计划**：\n下一段需要能定位。RAG 检索增强生成。"
    weekly_text = ("# 周报验收\n## 概览\n集成测试覆盖了三类设备，已经合入的改动进入验收。\n\n"
                   "开发组补上了跨设备的回归用例，下一轮将核对记录与实测结果。"
                   "\n## 设备实测\n本周内容。VectorNode 测得 18.75 ms。")
    store = Store(db)
    try:
        today = datetime.now(BEIJING).date()
        store.save_summary_job("daily", today.isoformat(), (today + timedelta(days=1)).isoformat(),
                               "blocked", now=now, attempts=1, error="HTTP 401 code=invalid_api_key 隔离请求失败示例")
        # 两种真实界面状态：旧记录只有通用 404，新记录已核对具体响应。材料与凭据均为合成。
        for offset, verified in ((72, False), (73, True)):
            day = today - timedelta(days=offset)
            key = ("daily", day.isoformat(), (day + timedelta(days=1)).isoformat())
            ident = f"resp_offline_{offset}"
            store.start_summary_request(key, {"signature":"isolated", "active_api_profile":"test",
                "api":{"model":"test", "base_url":"https://fixture.invalid/v1"}, "summary":{},
                "report_info":{"prepared":{"blocks":[["隔离材料", []]]}}}, now-10)
            store.update_summary_request(key, response_id=ident, request_id=f"req_offline_{offset}")
            if verified:
                store.mark_response_missing(key, ident)
            store.save_summary_job(*key, "blocked", now=now-1, error="HTTP 404：API 请求未成功")
        poll_day = today - timedelta(days=74)
        failed_day = poll_day - timedelta(1)
        failed_key = ("daily",failed_day.isoformat(),(failed_day+timedelta(1)).isoformat())
        store.start_summary_request(failed_key, {"api":{"model":"test"},"active_api_profile":"test","signature":"terminal",
            "report_info":{"prepared":{"blocks":[["隔离材料",[]]]}}}, now-400)
        store.update_summary_request(failed_key, response_id="resp_offline_server_failure",
            result={"response_status":"failed","response_error_code":"server_error",
                    "choices":[{"finish_reason":"incomplete","message":{"content":""}}]})
        store.conn.execute("UPDATE summary_requests SET accounted=1 WHERE kind=? AND start_date=? AND end_date=?", failed_key)
        store.save_summary_job(*failed_key,"blocked",now=now-5,error="旧版提示：检查输出额度")
        poll_key = ("daily", poll_day.isoformat(), (poll_day + timedelta(days=1)).isoformat())
        store.start_summary_request(poll_key, {"signature":"isolated-poll"}, now-300)
        store.update_summary_request(poll_key, response_id="resp_offline_wait")
        store.save_summary_job(*poll_key, "retry", now=now, attempts=1, next_attempt_at=now+3600,
                               error="服务端仍在生成")
        for offset in (65, 66):
            start = today - timedelta(days=offset)
            store.save_summary_job("daily", start.isoformat(), (start + timedelta(days=1)).isoformat(),
                                   "pending", now=now, error="今日模型预算已用尽（已用 ¥21.31，日上限 ¥10.00）。北京时间次日零点后自动检查")
        midnight = int(datetime.combine(today, datetime.min.time(), BEIJING).timestamp())
        report_dir = root / "data" / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        archive = report_dir / "reader-fixture.html"
        source = """<article><h1>桌面验收摘要</h1><p>已有报告保留原来的图表。</p>
        <section data-topic="实测"><h2>主题 🧪</h2><p>保留原有批注和正文标点。</p><table data-bars="2"><caption>同设备延迟</caption>
        <tr><th>方案</th><th>实测</th></tr><tr><td>甲</td><td>20 ms</td></tr><tr><td>乙</td><td>10 ms</td></tr></table>
        <figure data-illustration="compare"><figcaption>两个实测入口</figcaption><ul>
        <li data-icon="browser">网页入口</li><li data-icon="phone">手机入口</li></ul></figure></section>
        <section><h2>后续计划</h2><figure><figcaption>复现流程</figcaption><ol><li>复测</li><li>核对</li></ol></figure></section>
        <section data-topic="今日简讯"><h2>今日简讯</h2><p><strong>导出更新。</strong>可保存本地表格。</p></section></article>"""
        issue = newspaper.prepare(source, "日报", md_to_html, set(), lambda _: "", period="daily")
        document = newspaper.page(issue, "日报", today.isoformat(), "隔离材料")
        archive.write_text(document.replace("</body>", "<script>document.title='旧文件脚本已执行'</script></body>"), encoding="utf8")
        report_id = store.add_summary("", midnight-86400, midnight, 1, text, "daily", str(archive))
        topic_sources = {(today-timedelta(days=1)).isoformat(): content_hash("检索增强生成。")}
        store.start_topic("rag", "RAG", {})
        store.finish_topic("rag", [{"id":1,"title":"检索进展","body":"旧信息。"}], topic_sources, True)
        store.start_topic("rag", "RAG", {})
        store.finish_topic("rag", [{"id":1, "title":"检索进展", "body":"旧信息。追加召回结果。", "title_new":False,
                                    "parts":[["旧信息。", False], ["追加召回结果。", True]],
                                    "visual":{"kind":"steps","caption":"检索流程","items":["召回","评估"]},
                                    "picture":{"kind":"illustration","mode":"process","caption":"从文档到复验","items":[
                                        {"icon":"files","label":"载入文档"},{"icon":"test","label":"验收召回结果"}]},
                                    "picture_new":True}], topic_sources, True,
                           meta={"keywords":["RAG","检索增强"],"overview":"新的复验结果可读。","baseline":False})
        # 这份历史周报只有数据库正文，阅读器应从同期已选本机图片恢复图文版。
        from PIL import Image
        media = root / "data" / "media" / "reader-benchmark.png"
        media.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (128, 80), "teal").save(media)
        image_row = store.insert_message(Msg(msg_id="reader-photo", group_id="90001", ts=now - 4*86400,
            text="VectorNode 实验", msg_type="mixed", image_urls=["fixture:reader"]))
        image_id = store.conn.execute("SELECT id FROM message_images WHERE message_row=?", (image_row,)).fetchone()[0]
        store.set_image_result(image_id, media_path=str(media), vision_text="VectorNode 测得 18.75 ms。")
        store.set_image_include(image_id, True)
        weekly_id = store.add_summary("", now - 86400 * 7, now - 86400, 1, weekly_text, "weekly")
        store.add_summary("", now - 86400 * 35, now - 86400 * 7, 1, "# 月报验收\n本月内容。", "monthly")
        msg_id = store.insert_message(Msg(msg_id="reader-test-no-qq", group_id="90001",
                                          sender_name="验收作者", text="关联消息验收文本"),
                                      bot_uin="100001")
        # 填满首页一屏，检查密集表格在真实窗口能同时容纳多少完整行。
        for index in range(26):
            store.insert_message(Msg(msg_id=f"compact-{index}", group_id=str(90001+index%2),
                group_name=("检索测试群", "协议测试群")[index%2], sender_id="100003", sender_name="隔离群友",
                ts=now-700-index*18, text=("RAG 检索评估已完成，召回结果与前次记录一致。",
                                           "已用隔离 SQLite 核对消息顺序。")[index%2]), bot_uin="100001")
        photo = store.insert_message(Msg(msg_id="local-photo", group_id="90002", sender_id="100003",
            sender_name="隔离图片", ts=now-600, msg_type="mixed", image_urls=["fixture:local"],
            text="长文本图片验收。" * 60 + "全文末尾可见"), bot_uin="100001")
        store.conn.execute("UPDATE messages SET media_state='filtered' WHERE id=?", (photo,))
        store.conn.execute("UPDATE message_images SET media_state='filtered',ocr_text=? WHERE message_row=?",
                           ("图中是设备说明。" * 35 + "重置之后恢复。" * 25, photo))
        # 首页第二页包含一条早于规则和服务启动的消息，详情三个字段分别提供真实命中。
        for index in range(310):
            store.insert_message(Msg(msg_id=f"older-page-{index}", group_id="90002", sender_id="100003",
                sender_name="隔离群友", ts=now-(1600 if index < 300 else 5000)-index//3, text="历史分页验收"), bot_uin="100001")
        archive = store.insert_message(Msg(msg_id="old-hit", group_id="90002", sender_id="100003",
            sender_name="隔离群友", ts=now-4200, text="🧪 旧记录重置。" + "历史原文。" * 80 + "末尾再重置。",
            msg_type="mixed", image_urls=["fixture:archive"]), bot_uin="100001")
        store.conn.execute("UPDATE message_images SET media_state='filtered',ocr_text=?,vision_text=? WHERE message_row=?",
                           ("旧图 OCR 标出重置。", "旧图语义包含重置。", archive))
        store.record_api_call(ts=now, purpose="摘要总结", source_ids=[msg_id], model="验收模型",
                              usage={"prompt_tokens": 10, "completion_tokens": 2},
                              cost_cny=0.0012, cost_usd=0.0001, status="ok", provider="OpenAI 官方",
                              service_tier="flex", pricing={"base_url": "https://api.openai.com/v1"})
        store.record_api_call(ts=now-86400, purpose="摘要总结", source_ids=[], model="验收模型",
                              usage={"prompt_tokens":2, "completion_tokens":2}, cost_cny=.00014, cost_usd=.00002,
                              status="完成", provider="OpenAI 官方", pricing={"currency":"USD"})
        store.record_api_call(ts=now-3*86400, purpose="图片理解", source_ids=[], model="验收图像",
                              usage={"prompt_tokens":10, "completion_tokens":12}, cost_cny=.04,
                              status="完成", provider="人民币供应商", pricing={"currency":"CNY"})
        store.record_api_call(ts=now, purpose="自动图片理解", source_ids=[], model="验收模型",
                              usage=None, cost_cny=None, status="unknown")
    finally:
        store.close()
    # 旧 Tk 界面去掉标题号和粗体标记，两个可导航标题之间多一个换行。
    offset = len("桌面验收摘要\n主题 🧪\n保留 ")
    save_review(db, report_id, content_hash(text), read_state="skimmed",
                annotations=[{"start": offset, "end": offset + 4, "text": "原有批注", "level": "blue"}])
    logs = db.parent / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "service.log").write_text(
        "2026-11-14 05:00:00 INFO    msgx.llm     API 开始上传：测试请求\n"
        "2026-11-14 05:00:01 INFO    msgx.llm     API 响应头已收到：HTTP 200；正在接收结果\n"
        "2026-11-14 05:00:02 INFO    msgx.llm     API 请求成功 · 摘要总结 · 验收记录\n"
        "2026-11-14 05:00:03 INFO    msgx.llm     API 内容摘要 · 正文中含有“请求失败”的字样\n"
        "2026-11-14 05:00:04 WARNING msgx.llm     LLM 请求最终失败（模拟）\n"
        "2026-11-14 05:00:05 WARNING msgx.summary_scheduler 自动日报失败：2026-11-11 至 2026-11-12，第 1 次，状态 retry（BackgroundResponsePending）\n"
        "2026-11-14 05:00:06 WARNING msgx.summary_scheduler 后台结果待取回 · 日报 2026-11-11 至 2026-11-12：本次后台结果查询连接中断。预计下次查询同一响应 05:01:06（北京时间）\n",
        encoding="utf-8")
    save_review(db, weekly_id, content_hash(weekly_text), read_state="deep")
    return {"id": report_id, "db": str(db)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path, help="新建或空置的临时目录")
    args = ap.parse_args()
    root = args.root.resolve()
    if root.exists() and any(root.iterdir()):
        ap.error("只可写入新建或空置的隔离目录")
    print(json.dumps(seed(root), ensure_ascii=False))
