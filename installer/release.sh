#!/usr/bin/env bash
# Windows 发布入口：构建、核对附件并签署更新清单。
set -euo pipefail

fail() { printf '发布停止：%s\n' "$*" >&2; exit 1; }
usage() { printf '用法：bash installer/release.sh [--sign-only]\n'; }
[[ $# -le 1 ]] || { usage >&2; exit 2; }
mode=${1:-}
case "$mode" in
    ''|--sign-only) ;;
    --help|-h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

command -v cygpath >/dev/null || fail '请使用 Windows 的 Git Bash。'
if [[ -n ${BASH_SOURCE[0]:-} ]]; then
    cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
else
    # 发版入口还在开发分支时，也可从 Git 读取脚本，在当前 main 检出中执行。
    cd -- "$(git rev-parse --show-toplevel)"
fi
export PYTHONUTF8=1

# 同时支持已初始化的 Conda 和只把 condabin 加入 PATH 的安装。
if [[ -n ${CONDA_EXE:-} ]]; then
    conda_bin=$(cygpath -u "$CONDA_EXE")
elif ! conda_bin=$(type -P conda.exe); then
    wrapper=$(type -P conda.bat) || fail '找不到 Conda，请按 README 准备项目环境，或设置 CONDA_EXE。'
    conda_bin="$(dirname -- "$wrapper")/../Scripts/conda.exe"
fi
[[ -x "$conda_bin" ]] || fail "找不到 conda.exe：$conda_bin"
run=("$conda_bin" run -n "${MSGX_CONDA_ENV:-msgx}" --no-capture-output)
metadata=$("${run[@]}" python -s - <<'PY'
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path("src").resolve()))
from msgx import __version__, conda_runtime

conda_runtime.require_environment()
desktop = json.loads(Path("desktop/package.json").read_text(encoding="utf-8"))
print(__version__, desktop["engines"]["node"].removeprefix(">="), desktop["devDependencies"]["electron"])
PY
)
read -r version min_node electron_version <<< "${metadata%$'\r'}"
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "更新清单需要三段版本号，当前为 $version"

# 优先使用 PATH 中的 Node，再从 nvm-windows 选择满足项目要求的已安装版本。
supports_node() {
    local actual
    actual=$("$1" -p 'process.versions.node' 2>/dev/null) || return 1
    printf '%s\n' "$min_node" "${actual%$'\r'}" | sort -V -C
}
node_bin=$(type -P node.exe || true)
if [[ -z $node_bin ]] || ! supports_node "$node_bin"; then
    node_bin=''
    nvm_dir=$(cygpath -u "${NVM_HOME:-$LOCALAPPDATA/nvm}")
    while IFS= read -r candidate; do
        if [[ -x $candidate ]] && supports_node "$candidate"; then node_bin=$candidate; break; fi
    done < <(printf '%s\n' "$nvm_dir"/v*/node.exe | sort -Vr)
fi
[[ -n $node_bin ]] || fail "需要 Node.js $min_node 或更新版本。"
export PATH="$(dirname -- "$node_bin"):$PATH"
node_win=$(cygpath -am "$node_bin")
key=$(cygpath -am "${MSGX_RELEASE_KEY:-$LOCALAPPDATA/msgx-release-signing/update-private.pem}")
out="installer/dist/release/$version"

# 各版本共用后台构建目录，同一仓库中同时只运行一次。
mkdir -p installer/dist
lock=installer/dist/.release-lock
mkdir "$lock" 2>/dev/null || fail "另一个发布可能正在运行。若上次被强制结束，确认进程已退出后移除空目录 $lock。"
trap 'rmdir -- "$lock"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# 构建使用当前检出的文件；补签只操作已经生成的附件。
if [[ $mode != --sign-only ]]; then
    tracked=$(git status --porcelain --untracked-files=no) || fail '无法读取工作区状态。'
    [[ -z $tracked ]] || fail '请先提交已跟踪文件的修改，再构建正式包。'
    "${run[@]}" python -s - "$version" <<'PY'
import re
import subprocess
import sys
from pathlib import Path
from packaging.version import Version

stable = re.compile(r"v?\d+\.\d+\.\d+")
target = Version(sys.argv[1])
tags = subprocess.check_output(["git", "tag", "--list"], text=True).splitlines()
root = Path("installer/dist/release")
built = [d.name for d in root.glob("*") if d.is_dir()]
known = [Version(name.removeprefix("v")) for name in tags + built if stable.fullmatch(name)]
if known and target <= max(known):
    raise SystemExit(f"源码版本须高于已有稳定标签及正式构建目录 {max(known)}。已有成品仅补签请使用 --sign-only。")
PY
fi

if [[ $mode != --sign-only && -e $out/latest.yml.sig ]]; then
    fail "v$version 已有签名清单，原成品保存在 $(cygpath -am "$out")。"
fi
[[ -f $key ]] || fail "找不到发布私钥：$key。可用 MSGX_RELEASE_KEY 指定已有私钥。"
printf '消息萃取 v%s · Node %s · Conda %s\n' "$version" "$("$node_bin" --version)" "${MSGX_CONDA_ENV:-msgx}"

if [[ $mode != --sign-only ]]; then
    printf '构建项目后台…\n'
    "${run[@]}" python -s installer/build_backend.py

    # 复用符合锁文件的安装，避免每次发布都删除开发用的 Electron。
    if ! "$node_bin" - <<'JS'
const fs = require('node:fs');
const { isDeepStrictEqual } = require('node:util');
const lock = require('./desktop/package-lock.json').packages;
delete lock[''];
const installed = './desktop/node_modules/.package-lock.json';
if (!fs.existsSync(installed)) process.exit(1);
const actual = JSON.parse(fs.readFileSync(installed, 'utf8')).packages;
const present = Object.keys(lock).every(dir => fs.existsSync('desktop/' + dir + '/package.json'));
process.exitCode = isDeepStrictEqual(actual, lock) && present ? 0 : 1;
JS
    then
        had_dev_exe=0
        if [[ -f desktop/node_modules/electron/dist/msgx-desktop.exe ]]; then had_dev_exe=1; fi
        npm ci --prefix desktop --include=dev --no-audit --no-fund
        if (( had_dev_exe )); then npm run setup-runtime --prefix desktop; fi
    fi

    # 仅复用同版本的本地 Electron；新机器沿用构建器自身的下载流程。
    cache=installer/dist/electron-runtime
    args=()
    if [[ -f $cache/electron.exe && -f $cache/version && $(tr -d '\r\n' < "$cache/version") == "$electron_version" ]]; then
        args=(--electron-zip "$cache")
    fi
    if [[ -z ${ELECTRON_BUILDER_CACHE:-} && -d .ui/installer-build/cache ]]; then
        export ELECTRON_BUILDER_CACHE="$(cygpath -am .ui/installer-build/cache)"
    fi
    printf '构建 Windows 安装包…\n'
    if "${run[@]}" "$node_win" installer/build-installer.mjs "${args[@]}"; then
        :
    else
        rc=$?
        # 本轮新建的半成品留作排错；无清单时隔离目录，修正后可直接重跑。
        if [[ -d $out && ! -e $out/latest.yml ]]; then
            partial="$out-incomplete-$(date +%Y%m%d-%H%M%S)-$$"
            "${run[@]}" python -s - "$out" "$partial" <<'PY'
import sys
from pathlib import Path

base = Path("installer/dist/release").resolve()
source, dest = (Path(arg) for arg in sys.argv[1:])
if any(p.is_symlink() or p.resolve().parent != base for p in (source, dest)) or dest.exists():
    raise SystemExit("无法确认未完成构建的归档目录，请检查本轮输出。")
source.rename(dest)
PY
            printf '本轮未完成的构建保存在 %s\n' "$(cygpath -am "$partial")" >&2
        fi
        exit "$rc"
    fi
fi

# 用更新器的解析规则取得实际包名，防止只签名时误用其他版本的清单。
[[ -s "$out/latest.yml" ]] || fail "没有找到 $out/latest.yml，请先运行完整构建。"
artifacts=$("$node_bin" --input-type=module - "$out" "$version" <<'JS'
import fs from 'node:fs';
import { createRequire } from 'node:module';
import signing from './installer/signed-feed.cjs';
import { componentName, componentHash, componentBackupTag, sha256 } from './installer/portable-protocol.mjs';
const [dir, expected] = process.argv.slice(2);
const requireApp = createRequire(new URL('./desktop/package.json', import.meta.url));
const { parseUpdateInfo } = requireApp('electron-updater/out/providers/Provider');
const info = signing.parseManifest(fs.readFileSync(dir + '/latest.yml', 'utf8'), parseUpdateInfo, false);
if (info.version !== expected) throw new Error('更新清单版本 ' + info.version + ' 与源码版本 ' + expected + ' 不一致。');
const backup = dir + '/' + componentName;
const hasBackup = fs.existsSync(backup);
if (hasBackup && await sha256(backup) !== componentHash) throw new Error('备用 ZIP 的 SHA-256 不符：' + backup);
process.stdout.write([info.files[0].url, componentBackupTag, hasBackup ? componentName : ''].join(' '));
JS
)
read -r core backup_tag component <<< "$artifacts"
assets=(Setup.exe "$core" "$core.blockmap" latest.yml)
for file in "${assets[@]}"; do
    [[ -s "$out/$file" ]] || fail "构建附件缺失：$out/$file"
done
printf '签署本版更新清单，请在终端按提示输入私钥口令…\n'
"${run[@]}" "$node_win" installer/sign-release.mjs "$out" "$key" ||
    fail '请查看上方签名错误。修正后可用 bash installer/release.sh --sign-only 重试。'
printf '发布附件目录：%s\n' "$(cygpath -am "$out")"
printf '程序与更新必传附件（5 个）\n'
printf '  %s\n' "${assets[@]}" latest.yml.sig
if [[ -n $component ]]; then
    printf '可选离线 ZIP（备用下载固定取自 %s Release，同一组件只需上传一次）\n  %s\n' "$backup_tag" "$component"
fi
if [[ $mode == --sign-only ]]; then
    printf '若续签的是只从本仓库下载组件的旧安装包，仍需同时上传配套 ZIP。\n'
fi
