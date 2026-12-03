"""回环验证真实 NSIS 组件准备流程。参数：makensis.exe 路径、x86-unicode 插件目录。"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PRIMARY = "/upstream/component.zip"
BACKUP = "/component.zip"
PROBE = r'''
Unicode true
RequestExecutionLevel user
SilentInstall silent
Name "msgx component test"
OutFile "probe.exe"
!addplugindir /x86-unicode "${PLUGIN_DIR}"
!include LogicLib.nsh
!include FileFunc.nsh
!include nsDialogs.nsh
!include "${STDUTILS}"
!define isUpdated "0 = 1"
!macro MUI_HEADER_TEXT title subtitle
!macroend
!include "${COMPONENT_NSH}"
!insertmacro MsgxProtocolFunctions
Section
  StrCpy $INSTDIR "$EXEDIR\原目录"
  ReadEnvStr $MsgxWantProtocol "MSGX_TEST_COMPONENT"
  Call MsgxPrepareProtocol
  StrCmp $MsgxProtocolStage "" done
  Rename "$MsgxProtocolStage\napcat\napcat.mjs" "$EXEDIR\accepted.txt"
  Call MsgxCleanupStage
  done:
SectionEnd
'''


class Feed(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append(self.path)
        body = self.server.content.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args):
        pass


def exercise(compiler, plugins, scratch, server):
    # 归档、DLL 和协议入口都是惰性夹具；安装器只在本测试目录中准备和读取它们。
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name in ("node.exe", "index.js", "wrapper.node", "napcat/napcat.mjs"):
            archive.writestr(name, b"fixture")
    good = buffer.getvalue()
    digest = hashlib.sha256(good).hexdigest()
    support = scratch / "support"
    support.mkdir()
    for name in ("NapCat-LICENSE.txt", "Node-LICENSE.txt", "NOTICE.txt", "msvcp140.dll",
                 "MSVCP140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (support / name).write_bytes(b"fixture")
    base = f"http://127.0.0.1:{server.server_port}"
    defines = {
        "PLUGIN_DIR": plugins,
        "STDUTILS": ROOT / "desktop/node_modules/app-builder-lib/templates/nsis/include/StdUtils.nsh",
        "COMPONENT_NSH": ROOT / "installer/protocol-component.nsh",
        "MSGX_PREPARE_SCRIPT": ROOT / "installer/prepare-protocol.ps1",
        "PROTOCOL_SUPPORT": support, "PROTOCOL_NAME": "component.zip", "PROTOCOL_HASH": digest,
        "PROTOCOL_URL": base + PRIMARY, "PROTOCOL_BACKUP_URL": base + BACKUP,
        "APP_FILENAME": f"Temp\\{scratch.name}\\probe",
    }
    spec = scratch / "probe.nsi"
    spec.write_text(PROBE, encoding="utf-8")
    subprocess.run([compiler, "/V1", "/INPUTCHARSET", "UTF8", *(f"/D{k}={v}" for k, v in defines.items()),
                    spec], cwd=scratch, check=True, timeout=40)
    old = scratch / "原目录" / "原设置.txt"
    old.parent.mkdir()
    old.write_bytes(b"keep")
    cache = scratch / "probe-components" / digest / "component.zip"
    accepted = scratch / "accepted.txt"

    def run(label, primary, backup, expected, *, ok=True, selected=True, keep_cache=False):
        if not keep_cache:
            cache.unlink(missing_ok=True)
        accepted.unlink(missing_ok=True)
        server.content = {PRIMARY: primary, BACKUP: backup}
        server.hits = []
        env = {**os.environ, "MSGX_TEST_COMPONENT": str(int(selected)), "MSGX_SETUP_ORIGIN": str(scratch)}
        result = subprocess.run([scratch / "probe.exe", "/S"], cwd=scratch, env=env, timeout=45)
        assert (result.returncode == 0) == ok, (label, result.returncode, server.hits)
        assert server.hits == expected, (label, server.hits)
        assert old.read_bytes() == b"keep" and accepted.exists() == (ok and selected), label
        if ok and selected:
            assert accepted.read_bytes() == b"fixture" and cache.read_bytes() == good, label
        print("通过", label)

    run("仅上游可用时完成组件准备", good, None, [PRIMARY])
    run("已验证缓存优先", None, None, [], keep_cache=True)
    cache.write_bytes(b"wrong")
    run("缓存损坏后从上游恢复", good, None, [PRIMARY], keep_cache=True)
    run("上游不可用后从项目备份下载", None, good, [PRIMARY, BACKUP])
    run("上游返回错误内容后从备份恢复", b"wrong", good, [PRIMARY, BACKUP])
    run("备份也校验失败时保留原安装", None, b"wrong", [PRIMARY, BACKUP], ok=False)
    run("两个来源均缺失时停止", None, None, [PRIMARY, BACKUP], ok=False)
    run("跳过 QQ 组件时无下载", None, None, [], selected=False)
    (scratch / "component.zip").write_bytes(good)
    run("同目录离线 ZIP 优先", None, None, [])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("makensis", type=Path)
    parser.add_argument("plugins", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="msgx-component-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Feed) as feed:
            thread = Thread(target=feed.serve_forever, daemon=True)
            thread.start()
            try:
                exercise(args.makensis.resolve(), args.plugins.resolve(), Path(tmp), feed)
            finally:
                feed.shutdown()
                thread.join()
