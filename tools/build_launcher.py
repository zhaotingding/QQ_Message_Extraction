"""重新构建轻量启动器，优先个人图标，干净克隆使用项目默认图标。"""
from datetime import datetime
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from msgx import conda_runtime
from msgx.app_icon import selected_icon  # 与运行窗口共用图标选择，避免两种入口各自回退。


def refresh_shell_icon(target: Path) -> None:
    import ctypes as C
    notify = C.windll.shell32.SHChangeNotify
    notify.argtypes = [C.c_long, C.c_uint, C.c_void_p, C.c_void_p]
    # 单文件 UPDATEITEM 实测不足以刷新 Explorer 大图；同时失效图标/缩略图缓存。
    # 只发送 Shell 通知，不删除缓存文件、修改关联或重启 Explorer。
    notify(0x08000000, 0x1000, None, None)  # SHCNE_ASSOCCHANGED | SHCNF_FLUSH
    notify(0x2000, 0x1005, C.c_wchar_p(str(target)), None)
    notify(0x1000, 0x1005, C.c_wchar_p(str(target.parent)), None)


def main() -> int:
    conda_runtime.require_environment()  # 构建依赖也必须来自本项目 Conda 环境。
    work = ROOT / ".ui" / "launcher-build"
    work.mkdir(parents=True, exist_ok=True)
    command = conda_runtime.command("-m", "PyInstaller", "--noconfirm", "--onefile", "--noconsole",
               "--name", "QQ_Message_Extraction", "--distpath", str(work / "dist"),
               "--workpath", str(work / "build"), "--specpath", str(work), "--paths", str(ROOT / "src"),
               str(ROOT / "tools" / "exe_main.py"))  # 仅共享标准库环境选择器，不收集业务模块。
    icon = selected_icon(ROOT)
    if icon:
        command.extend(["--icon", str(icon)])
    subprocess.run(command, cwd=ROOT, check=True)
    target = ROOT / "QQ_Message_Extraction.exe"
    if target.exists():
        backup = ROOT / ".ui" / "launcher-backups"
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup / f"QQ_Message_Extraction-{datetime.now():%Y%m%d-%H%M%S}.exe")
    staged = target.with_suffix(".new.exe")
    try:
        shutil.copy2(work / "dist" / target.name, staged)
        staged.replace(target)
    except PermissionError as exc:
        raise SystemExit(f"无法替换启动器，请关闭正在运行的启动器后重试：{target}") from exc
    finally:
        staged.unlink(missing_ok=True)
    if sys.platform == "win32":
        refresh_shell_icon(target)
    print(f"启动器已更新：{target}；图标：{icon or '默认图标'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
