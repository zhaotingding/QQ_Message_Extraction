"""运行 Python 回归套件，含旧 Tk 对照界面。产品窗口由 electron_smoke.cjs 单独验收。

用法（在项目根目录）：
    conda run -n msgx --no-capture-output python -s tests\\run_all.py

各组测试使用独立子进程运行，避免模拟对象和临时配置跨组泄漏。
现有脚本使用标准库 unittest 或行为断言，不需要额外测试框架。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = HERE.parent
sys.path.insert(0, str(PROJ / "src"))  # 套件不借用外层项目的运行入口。
from msgx import conda_runtime

SUITES = [
    ("群发二次确认、退群留档与本机接口", "test_group_actions.py"),
    ("可编辑图片主题规则", "test_image_rules.py"),
    ("深浅主题与本地外观保存", "test_theme.py"),
    ("复选框勾选样式", "test_check_style.py"),
    ("项目 Conda 环境、轻量 EXE 与离线诊断", "test_startup.py"),
    ("存储查询与迁移工作量", "test_storage_queries.py"),
    ("后台只读与协议任务关闭", "test_onebot_reads.py"),
    ("YAML 配置与持久化", "test_yaml_config.py"),
    ("本地图片初筛与独立API", "test_image_analysis.py"),
    ("摘要提示词动态观察与恢复", "test_prompt_evolution.py"),
    ("手动主题报取材、增量修订与恢复", "test_topic_reports.py"),
    ("自动化设置与HTTP闭环", "test_automation_gui.py"),
    ("大号分支与历史数据隔离", "test_accounts.py"),
    ("API 配置与密钥安全", "test_api_settings.py"),
    ("过滤规则", "test_filters.py"),
    ("可编辑发言人过滤名单", "test_sender_filters.py"),
    ("摘要流式响应与确认恢复", "test_summary_recovery.py"),
    ("后台摘要断线与重启恢复", "test_background_summary.py"),
    ("计费口径", "test_cost.py"),
    ("逐请求消费明细", "test_usage.py"),
    ("每日消费趋势", "test_usage_chart.py"),
    ("LLM 调用层", "test_llm.py"),
    ("大摘要 HTTP 上传", "test_transport.py"),
    ("日周月摘要、完整材料与分块恢复", "test_period_summary.py"),
    ("摘要阅读元数据", "test_summary_review.py"),
    ("摘要批注与阅读界面", "test_reader_review_gui.py"),
    ("摘要朗读：分段、调度与引擎降级", "test_tts.py"),
    ("摘要朗读界面：按钮、高亮与切文停读", "test_reader_voice_gui.py"),
    ("自动周期任务与失败恢复", "test_period_scheduler.py"),
    ("安装组件与账号配置", "test_managed_napcat.py"),
    ("媒体校验", "test_media.py"),
    ("群列表属主", "test_groups.py"),
    ("当日群活跃度与群筛选", "test_group_activity.py"),
    ("Electron 消息首屏读取与组合筛选", "test_message_list_view.py"),
    ("旧 Tk 实时消息详情与筛选界面", "test_realtime_gui.py"),
    ("关键词消息与只读历史检索", "test_message_keywords.py"),
    ("无额外推理与过滤链路", "test_pipeline.py"),
    ("服务生命周期", "test_service.py"),
    ("服务日志与脱敏", "test_service_logging.py"),
    ("接收服务异常恢复与原始输出", "test_service_recovery.py"),
    ("断线原因与重连", "test_connection.py"),
    ("二维码刷新与协议恢复", "test_login.py"),
    ("手动强制重启与进程隔离", "test_napcat_restart.py"),
    ("旧 Tk 界面构建", "test_gui.py"),
    ("旧 Tk 界面操作反馈", "test_gui_feedback.py"),
    ("Windows 图标实际像素", "test_icon_windows.py"),
    ("与我相关的消息", "test_related_messages.py"),
]


def main() -> int:
    try:
        conda_runtime.require_environment()
    except RuntimeError as exc:
        print(str(exc))
        return 1

    env = {k: v for k, v in os.environ.items() if k.upper() not in {
        "MSGX_ROOT", "MSGX_PREFS", "MSGX_CONFIG", "MSGX_PROGRAM_RESOURCES", "MSGX_TEST_CREDENTIALS",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_ADMIN_KEY",
        "ONEBOT_ACCESS_TOKEN"} and not k.upper().endswith(("_API_KEY", "_ACCESS_TOKEN"))}
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env.update(MSGX_CONDA_ENV=conda_runtime.environment_name(), PYTHONNOUSERSITE="1", PYTHONPATH=str(PROJ / "src"))
    results: list[tuple[str, int]] = []
    for title, script in SUITES:
        print("=" * 62)
        print(f"  {title}  ({script})")
        print("=" * 62)
        with tempfile.TemporaryDirectory(prefix="msgx-regression-") as isolated:
            r = subprocess.run([sys.executable, "-s", str(HERE / script)], cwd=PROJ,
                               env={**env, "MSGX_ROOT": isolated})
        results.append((title, r.returncode))
        print()

    print("=" * 62)
    print("  汇总")
    print("=" * 62)
    for title, rc in results:
        print(f"  [{'通过' if rc == 0 else '失败'}] {title}")

    failed = [t for t, rc in results if rc != 0]
    if failed:
        print(f"\n有 {len(failed)} 组测试失败：{', '.join(failed)}")
        return 1
    print("\n全部测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
