# 消息萃取（MsgX）

**Windows 10 / 11 x64** · **[v2.0.2](https://github.com/zhaotingding/QQ_Message_Extraction/releases/tag/v2.0.2)** · [下载 Setup.exe](https://github.com/zhaotingding/QQ_Message_Extraction/releases/download/v2.0.2/Setup.exe)

在多个 QQ 群里找回复、查关键词、查看图片识别结果。开启摘要后，还可以把一周的讨论整理成图文报告。

[快速安装](#快速安装) · [界面预览](#界面预览) · [源码启动](#快速开始) · [使用与排障](docs/使用与排障.md)

![消息萃取 2.0.2 界面总览。回复列表、关键词命中和图文日报中的检索耗时对比](docs/images/msgx-overview.png)

## 快速安装

1. 打开 [v2.0.2 发布页](https://github.com/zhaotingding/QQ_Message_Extraction/releases/tag/v2.0.2)，在 **Assets** 下载 `Setup.exe`。要接收新消息，安装时勾选 QQ 接收组件。
2. 打开应用，选择「开始扫码登录」，用手机 QQ 确认。在「群组与消息过滤」里选好要统计的群并保存。
3. 回到主页，确认目标账号收到了一条新群消息。如果服务已停止，点绿色电源键启动。已有 NapCat 的用户可直接看[外部协议端配置](#接入-qq-与-napcat)。

> 只收消息可以留空 API 密钥。生成报告、更新提示词或调用图片分析时，相应材料会发送给你配置的 API 服务商，可能产生费用。群发须先预览、逐群勾选并确认。

## 界面预览

[回复筛选](#谁回复了我) · [关键词定位](#从关键词回到群聊) · [图文报告](#从日报跳到图表)

以下是 v2.0.2 的界面局部。群聊、账号、图表和报告均使用演示数据。

### 谁回复了我

在「实时消息 → 与我相关」里，先看「我发出的」，再切到「回复我的」。单独 @ 你或引用你发言的短消息也能看到。

![从群活跃度切换到与我相关，分别查看本人发言和收到的回复](docs/images/msgx-replies.gif)

### 从关键词回到群聊

在「实时消息 → 关键词消息」里点一条命中，查看同一个群的前后文。点「返回关键词消息」继续查下一条。

![点开命中“缓存”的消息，查看同群历史并返回原结果列表](docs/images/msgx-context.gif)

### 从日报跳到图表

打开「摘要阅读」，从日报目录点进数据图，再切到「批注与朗读」记下要复核的问题。想持续跟进一个话题，可以用「主题报」合并多份日报里的进展。

![日报目录跳到检索耗时对比图，再切换到批注与朗读查看重点和心得](docs/images/msgx-reader.gif)

## 安装与使用索引

v2.0.2 还降低了后台 OCR 的 CPU 占用，改进了接收服务停服、群操作核对和过期图片清理。[完整更新日志](CHANGELOG.md)

| 你现在要做什么 | 从这里开始 |
|---|---|
| 安装或更新桌面应用 | [安装版](#安装版) |
| 从源码开发、测试 | [源码快速开始](#快速开始) |
| 启动或更新源码版 | [日常启动](#日常启动) · [更新项目](#更新项目) |
| 亲自核对安装与升级是否成功 | [两条手动验收路线](docs/使用与排障.md#手动验收与恢复个人设置) |
| 接入自己的 QQ 群 | [接入 QQ 与 NapCat](#接入-qq-与-napcat) |
| 报权限错误、不收消息、摘要失败 | [常见问题](#常见问题) |
| 改代码、跑测试、构建 EXE | [参与开发](#参与开发) |
| 查功能细节、配置或日志 | [使用与排障](docs/使用与排障.md) |

## 安装版

打开对应版本的 **Assets**，下载并双击 `Setup.exe`。它会取得并校验主程序，然后让你选择安装目录和 QQ 接收组件。要收消息就勾选组件，只读历史可跳过，以后也能补装。较早的 Release 如果只提供版本化安装程序，下载 `msgx-setup-<版本>-x64.exe` 即可。[GitHub Releases](https://github.com/zhaotingding/QQ_Message_Extraction/releases)

1. 双击 Windows x64 安装包，为当前用户安装。安装向导默认显示原程序目录或新装默认位置，也可以点「浏览」选择新的或空的程序目录。手动换目录时，确认后由原卸载器移除旧程序，再安装到新位置，个人资料留在原地。程序和业务运行时随包提供，无需先安装 Conda、Node.js 或 Git。
2. 选装 QQ 接收组件后，向导会将 NapCat 和 NTQQ 放入所选程序目录的 `NapCat/`。首次打开选「开始扫码登录」，用手机 QQ 确认。在主页看到目标账号收到的一条新群消息，即已验证接收成功。程序会记住账号，已有的外部 NapCat 配置继续生效。只收消息可留空 API 密钥。
3. 应用原地沿用已有资料。首次从已有资料的源码仓库 `installer/` 下运行安装包时，可自动识别该仓库。没有原资料的用户默认使用 `%LOCALAPPDATA%\msgx\profile`。见 [资料位置与复用](docs/使用与排障.md#安装版资料位置与复用)。

如果想把安装后的程序和源码放在同一个项目里，在目录页选择项目根下的 `installed/`。例如项目在 `D:\Dev\MCP\消息萃取-MCP`，程序便装到 `D:\Dev\MCP\消息萃取-MCP\installed`。该子目录不入库，既有资料继续在原处读写。

**已有安装版。** 新版本发布后，看到「帮助」蓝点时点「查看可用更新 → 更新并重启」，也可以手动点「帮助 → 检查更新」。应用会在原目录升级，重开后沿用原资料、设置和历史消息。若有消息正在入库，请等服务完成收尾。

安装版启动约 10 秒后、运行期间每 6 小时检查 GitHub 最新稳定 Release。客户端先用内置公钥验证更新清单，点击更新后才下载并核对安装包 SHA-512。清单签名与 Windows 代码签名相互独立，首次安装时可能显示“未知发布者”。

安装、卸载和更新实现统一在 [installer/](installer/)；新安装包输出到 `installer/dist/release/<版本>/`，隔离验收包在 `installer/dist/test/<版本>/`。已有 `.ui/installer-build/` 成品保留原位。测试包只用于本机更新验收，不作为正式发行包。

卸载时先正常关闭目标应用，再在 Windows「设置 → 应用 → 已安装的应用」选择「消息萃取」。仓库用户也可先运行 `./installer/uninstall.ps1 -WhatIf` 核对目标，再运行 `./installer/uninstall.ps1` 并确认。该入口只调用当前用户注册的卸载器，保留个人资料；测试实例需显式加 `-TestBuild`。详见 [卸载说明](docs/使用与排障.md#卸载安装版)。

## 读消息、看报告与查费用

| 页面 | 主要用途 |
|---|---|
| 主页 | 启停服务，中央浏览最近消息，右侧查看接收状态、费用和摘要进度 |
| 运行日志 | 查看服务日志和协议端日志，支持切换、刷新与打开目录 |
| 实时消息 | 默认打开群活跃度，可在「与我相关」切换全部相关、我发出的、回复我的，也可查看关键词命中或预览群发 |
| 设置 | 左侧搜索或选择 QQ 登录与连接、群组与消息过滤、模型与 API 密钥、日报与摘要、图片识别、外观与文件 |
| 用量明细 | 按 API 和模型查看 Token 与支出，美元、人民币各自汇总，按实际调用日期显示柱状图 |
| 摘要阅读 | 默认在程序内看日报、周报、月报和主题报的 HTML。点导图可跳到主线或具体图表，切换「批注与朗读」可标记周期报告和保存心得 |

消息列表中，单击群名或发送者会高亮同一标识，再点一次应用筛选。群和发送者可同时筛选，点「清除筛选」恢复全部消息。首页单行显示预览，点正文可看全文。群发间隔默认 30 秒，可在预览前修改。

在群活跃榜单击群名，看下方的趋势；再次点击同一群，回到主页查看该群的历史。退出群聊后，原有消息、图片和批注按接收账号保留。群发需要先预览、逐群勾选并确认，默认群间隔 30 秒。

日报最多展开两条主线，周报三到四条，月报四到五条。打开「摘要阅读」可从目录跳到报道、对比表或示意图。主题报在「自选主题」里填写关键词，也可从近期热点中选择；主动更新时会合并原稿和新的相关日报，标出这次的变化。

### 可选：开启模型摘要

打开「设置 → 模型与 API 密钥」，填写档案名称、服务地址、模型与密钥，保存后核对摘要和图片各自选中的档案。导出的公开 YAML 带凭据目标和可用的密钥指纹，密钥保存在当前 Windows 用户的凭据管理器。更换电脑可按档案重新填写。[模型、密钥及收费设置](docs/使用与排障.md#费用与-api-配置)

| 报告 | 生成时间（北京时间） | 材料 |
|---|---|---|
| 日报 | 每天 00:00 | 上个自然日的有效消息与选入的图片文字 |
| 周报 | 周一 00:00 | 上周日报 |
| 月报 | 每月 1 日 00:00 | 上月完整周报与边界日报 |
| 主题报 | 手动更新 | 与自选词匹配的历史日报、已有主题稿和新材料 |

用量页按 API、模型和用途查看支出，美元与人民币分列。每日预算 `llm.max_daily_cost_cny` 共享默认值 **100 元**，个人配置有值时优先。发起请求前按当日已记账费用判断；一次已发出的请求可能使累计额越过设定值。[预算与补报](docs/使用与排障.md#摘要失败)

### 可选：动态提示词与自动图片分析

「日报与摘要」可配置动态提示词。「图片识别」可单独指定模型、规则、每日张数和预算。OCR 与规则初筛在本地执行，启用模型分析时会把相应材料发送至所选服务商。[图片分析设置](docs/使用与排障.md#本地初筛与自动图片-api)

## 快速开始

以下命令供从源码运行的人使用。在可写的仓库根目录打开 PowerShell。Windows 10 / 11 x64，项目环境 Python 3.12 以上（推荐 3.13），Node.js 22.12 以上。

### 1. 环境要求

先用 `conda env list` 确认目标环境目录。自定义环境名或安装目录见[环境配置](docs/使用与排障.md#自定义环境名)。

### 2. 创建独立环境并安装依赖

```powershell
conda create -n msgx python=3.13 pip
conda run -n msgx --no-capture-output python -s -m pip --isolated install --no-user -e .
conda run -n msgx python -s -m pip check
```

### 3. 打开界面

```powershell
npm.cmd ci --prefix desktop
npm.cmd run setup-runtime --prefix desktop
conda run -n msgx --no-capture-output python -s -m msgx.main gui
```

前两条准备桌面依赖，在首次安装或桌面锁文件变化后运行。打开主界面后，在「设置 → QQ 登录与连接」选择相应组件或已有协议端。

## 先看权限要求

环境安装需要目标目录的写权限。日常运行使用普通用户权限。外部协议端使用了更高权限时，定向重启可能请求 UAC。[权限与路径排查](docs/使用与排障.md#权限错误)

## 接入 QQ 与 NapCat

### 1. 配置已有的外部协议端

安装版选装组件后即可扫码。源码版或已有 NapCat Shell 的用户可在「QQ 登录与连接」选择本机 NapCat 目录，并保存目标账号。[外部协议端配置](docs/使用与排障.md#napcat-配置)

### 2. 在应用中保存本机设置

在「群组与消息过滤」选择要统计的群并保存。配置已有 API 时确认所选档案和指纹。[设置保存位置](docs/使用与排障.md#配置保存位置)

### 3. 配置反向 WebSocket

使用外部协议端时，在目标账号的 OneBot 设置里配置反向 WebSocket，默认地址为 `ws://127.0.0.1:6700/onebot/ws`，token 与本机配置一致。

### 4. 启动接收并确认成功

点击主页绿色电源键启动。右侧显示「协议已连接」，收到该账号的一条新消息后即可验证接收。红色电源键停止服务，火箭按钮可重启目标协议端。

## 日常启动

直接打开已安装的桌面应用。源码用户在项目环境运行 `python -s -m msgx.main gui`，也可双击仓库根目录的 `QQ_Message_Extraction.exe`。对照旧 Tk 界面时，在项目环境安装 Tk，使用 `gui --legacy-tk`。同一份资料使用一个接收服务。

## 更新项目

复用原环境、原仓库和原数据位置；保留 `.ui/`、`data/`、凭据和 NapCat 安装。不要为了更新删除环境。
由你正常停止接收服务并关闭 GUI 后更新源码，再重新打开；启动器实现或图标不变时无需重建 EXE。
先保留自己的 Git 改动，不用强制重置覆盖它们。

**执行位置：更新后的仓库根目录；权限：环境可写的窗口。** 只有依赖声明变化或源码目录变化时重新安装：

```powershell
conda run -n msgx --no-capture-output python -s -m pip --isolated install --no-user -e .
conda run -n msgx --no-capture-output python -s -m pip --isolated check
```

前提是已设置首次安装时的环境选择；成功后按日常方式启动，核对原设置和历史。
如果 `desktop/package-lock.json` 更新，执行“打开界面”前两条 npm 命令更新桌面依赖。
跨目录复制数据库不属于普通升级，库内绝对路径不会自动改写；恢复清单及验收见[手动验收与恢复个人设置](docs/使用与排障.md#手动验收与恢复个人设置)。

## 常见问题

先按下面的现象找入口，不要把所有问题都归因于权限。

| 现象 | 先检查什么 |
|---|---|
| 找不到 `conda` | Conda 是否已安装、当前 PowerShell 是否能找到它；[处理方法](docs/使用与排障.md#找不到-conda) |
| 环境不存在或提示当前环境不符 | `conda env list`，以及环境名与 `MSGX_CONDA_ENV` 是否一致 |
| 拒绝访问、`PermissionError`、`WinError 5` | 报错路径、目录可写性、文件占用；[权限处理](docs/使用与排障.md#权限错误) |
| 双击 EXE 没打开界面 | `.ui/exe_error.log`、`.ui/gui_error.log`，再用源码命令查看错误 |
| 端口无法绑定 | 是否已有本项目服务占用端口；不要再启动第二个实例 |
| 服务运行但没消息 | 目标账号、NapCat 连接、QQ 登录、新事件和过滤规则；[接收排障](docs/使用与排障.md#服务运行但没有新消息) |
| 日报“已停止重试” | 仍在后台生成时等程序取回结果。服务端明确报告原响应不存在或生成失败后，可单独确认「重新生成日报」（可能再次计费）。见[摘要恢复](docs/使用与排障.md#摘要失败)。 |
| 消费估算与平台账单不同 | 对比 Token、币种、单价、缓存及倍率；高峰时段字段按 UTC 判断，平台扣费与本地估算分别核对 |
| 图片只显示占位符 | 查看下载和 OCR 日志；[图片排障](docs/使用与排障.md#图片与-ocr) |

排障时提供：**执行的命令、完整错误文字、是否管理员窗口、报错涉及的路径**。
不要提供 API 密钥、登录令牌或私人聊天正文。

## 参与开发

### 测试与修改

在仓库根目录的普通 PowerShell 中运行。Python 套件包含旧界面对照测试，环境缺少 Tk 时使用 `conda install -n msgx tk`。

```powershell
conda run -n msgx --no-capture-output python -s tests/run_all.py
conda run -n msgx --no-capture-output node tests/electron_smoke.cjs
npm.cmd test --prefix desktop
```

三个入口分别验证业务与旧界面、实际 Electron 窗口、安装资料与更新器。测试使用合成资料；Windows 凭据实写另行启用。[隔离回归说明](.agents/skills/msgx-maintenance/SKILL.md)

### 构建可选主 EXE

先关闭正在使用的源码启动器，再在项目环境中安装构建依赖并运行构建脚本。

```powershell
conda run -n msgx python -s -m pip --isolated install --no-user -e ".[build]"
conda run -n msgx --no-capture-output python -s tools/build_launcher.py
```

根目录的 `QQ_Message_Extraction.exe` 从源码和项目环境启动界面。旧启动器备份在 `.ui/launcher-backups/`。

### 构建 Windows 安装包

**协作分工。** 开发者按功能提交、测试并提 PR。负责人审查后 Squash 合入 `main`，决定何时发布，合并 PR 不会自动发版。发版前在 PR 中同步源码版本和 CHANGELOG。协作者用公钥构建，用独立测试密钥验收，正式私钥只由发布者保管。

**更新签名密钥。** 仓库随附客户端使用的 Ed25519 公钥。发布者将配对的加密私钥保存在 `%LOCALAPPDATA%\msgx-release-signing\update-private.pem`，也可以用环境变量 `MSGX_RELEASE_KEY` 指定已有私钥文件。换发布机器时从离线备份恢复原私钥。[发布公钥](installer/update-public.pem)

**构建并签名。** 发布机需要 Git for Windows、装有 `.[build]` 和 OpenSSL 3 的项目 Conda 环境，以及满足桌面要求的 Node.js。在 PR 合入 `main` 后切到对应提交，从仓库根目录打开 **Git Bash**。先同步已有标签，再运行发布脚本；本次版本的标签在构建成功后创建。

```bash
git fetch --tags origin
bash installer/release.sh
```

习惯用 PowerShell 时，在同一目录运行 `git -c 'alias.msgx-release=!bash installer/release.sh' msgx-release`，即可由 Git for Windows 调用自带的 Bash。

脚本读取源码版本，选择可用的 Node.js，构建后台和正式安装包。OpenSSL 提示时输入原私钥口令。签名工具核对安装包的大小、SHA-512 和包内公钥，成功后脚本列出 `installer/dist/release/<版本>/` 下的五个必传附件。构建目录中的组件 ZIP 单列为可选备份。若打包已成功、仅签名中断，在同一目录运行 `bash installer/release.sh --sign-only`。报错时提供失败阶段和末尾日志，私钥和口令留在本机。

选装 QQ 组件时，向导先查已校验的缓存和安装器同目录的 ZIP。需要联网时，先下载固定版本的上游归档。若上游下载失败或 SHA-256 不符，再尝试本项目的固定备份。当前组件的备份位置是 `v1.10.0` Release。两处文件使用同一个固定 SHA-256，校验和解压完成后才替换旧程序。[NapCat Windows x64 归档](https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42)

脚本核对已跟踪文件的工作区与暂存区，并比较正式标签和正式构建目录。已有一套成品只需补签时，运行 `bash installer/release.sh --sign-only`。

**在 GitHub 发布。** 新建稳定 Release，标签对应打包的提交和源码版本。上传 `Setup.exe`、版本化主程序 EXE、同名 `.exe.blockmap`、`latest.yml` 和 `latest.yml.sig`。提供在线备份时，将构建目录里的 `msgx-napcat-v4.18.42-x64.zip` 按原名上传到 `v1.10.0`，后续沿用该组件的版本可直接复用这份附件。新用户在线安装只需下载 `Setup.exe`。离线安装可将入口、主程序和组件 ZIP 放在同一目录。NapCat 归档附带非商用许可，公开再分发时另核对 NTQQ 组件授权。

组件下载地址在打包时写入安装器。只从本仓库下载组件的旧安装包仍需随 Release 提供配套 ZIP。要启用新下载顺序，先在已审核的源码上重新构建，再签署新清单。已公开发布的附件保留原样。

**本地安装向导验收。** 在仓库根目录的普通 PowerShell 中依次执行 `conda run -n msgx --no-capture-output python -s installer/build_backend.py` 和 `npm.cmd run build:installer --prefix desktop -- --local-preview`。输出在 `installer/dist/release/<版本>-project-local/`，包名带 `unsigned`，沿用同一安装标识，在线更新关闭。隔离的双版本更新验证见 [安装版与公开更新](.agents/skills/msgx-windows-release/references/windows.md#安装版与公开更新)。

### 文件分工

| 位置 | 用途 |
|---|---|
| [src/msgx/](src/msgx/) | Python 业务、进程控制与 Tk 对照界面 |
| [desktop/](desktop/) | Electron 界面、进程通信与桌面依赖锁文件 |
| [installer/](installer/) | 安装构建、NSIS 扩展、卸载入口及更新实现；`dist/` 为忽略的构建产物 |
| [tests/](tests/) | 隔离测试 |
| [tools/](tools/) | 构建、诊断和协议端辅助实现 |
| [pyproject.toml](pyproject.toml) | Python 依赖声明和包配置 |
| [config.yaml](config.yaml) | 团队共享默认配置 |
| [assets/](assets/) | 随源码分发的默认应用图标 |
| `.ui/` | 可选本机主配置、界面偏好、图标、启动器备份；不提交 |
| `data/` | 聊天数据库、图片、报告、日志；不提交 |

开发与验证约定见[重构开发规范](docs/重构开发规范.md)和[项目技能索引](AGENTS.md)。版本由 [src/msgx/__init__.py](src/msgx/__init__.py) 提供，历史变更见 [CHANGELOG.md](CHANGELOG.md)。

## 验证范围与许可

Python 业务回归、Electron 产品窗口与 Windows 安装专项各有独立入口。项目测试使用临时资料、模拟 QQ 和回环服务；实际扫码、用户原资料升级及服务商计费需在对应环境验证。[测试入口](.agents/skills/msgx-maintenance/SKILL.md) · [历史验证记录](CHANGELOG.md)

项目元数据中的许可为 `Proprietary`。
