# 桌面入口与已验证交互

证据路径相对仓库根目录。现行 Electron 交互和旧 Tk 历史用例分别注明日期。

## 现行 Electron 入口

开发分支的主页挂载实时列表，右栏显示接收概览或所选消息详情。消息页从群活跃度进入，日志页独立挂载。排查页面未显示时先找实际挂载点。

1.0.8 安装版通过桥接持有单进程的便携 NapCat；首次使用由已鉴权反向连接绑定账号。绿色开关表示点击启动，红色表示点击停止。启动器按外部配置和随包模式分别处理重启；仅收到本次目标账号的新群消息后标记接收成功。

- `src/msgx/main.py` 的 `gui` 默认启动 Electron，`--legacy-tk` 才进入旧界面。`desktop/main.cjs` 管窗口、受控 IPC、Python 子进程与退出；`preload.cjs` 暴露现有 `msgx:call`，renderer 不直接使用 Node、凭据或数据库。
- `desktop/bridge.py` 使用 `ServiceProcess`，分发业务操作；`settings_api.py` 复用 `prefs.update` 局部保存，`messages_api.py` 与 `reader_api.py` 复用 Store 和阅读/朗读实现。修正归属处，不复制整套业务到页面。
- 默认源码运行使用项目 Conda；安装版由 `installer/` 提供运行时与独立资料根。`MSGX_ROOT`、`MSGX_PREFS` 的有效值由当前入口决定，不能把程序安装目录当可写数据目录。安装模式按 [发布参考](../../msgx-windows-release/references/windows.md)处理。
- `reader_api._blocks/_display_text` 生成与旧阅读内容相容的显示文本，`renderer/reader.js` 用 `Array.from` 对齐字符偏移；批注写入校验 `content_hash`。修改文本渲染时核对换行、去 Markdown 标记及 emoji；不能直接用 JavaScript UTF-16 字符串下标代替已有字符坐标。
- 2026-12-01：默认图文阅读从独立的 `msgx://report/` 来源加载沙箱 HTML 子帧，按数据库 ID／主题标识取稿。旧批注和朗读仍用原文字符坐标。用 `node tests/electron_smoke.cjs --reader-only` 在项目 Conda 环境验证真实帧内的图表、锚点跳转、阅读模式切换、手输匹配词和已发布的增量高亮。
- 朗读仍由 `src/msgx/tts.py` 的 `Narrator` 处理，`reader_api.py` 仅传普通参数并读状态。下节 SAPI 线程与暂停经验可复用，Tk 的点击坐标、`Text` 索引及定时器则仅适用旧界面。
- 当前桌面验收入口为 `tests/electron_smoke.cjs`，从项目 Conda 环境运行，使用合成数据、模拟服务和实际 Electron 窗口。Python/Tk 测试通过不代表此入口通过；既有证据与本次实际结果分别报告。

## 首页筛选与详情

2026-12-22 在 2.0.1 后的隔离 Electron 窗口验证了「与我相关」。`messages.recent` 使用 `view=related`，`relation` 取 `all`、`self`、`reply`。回复包含单独 @ 和引用，同时命中只显示一次。关系参与请求标识，自动刷新和清除群或发送者时保留选择。首页的「仅看图片」不限制这里。检查[桌面查询](../../../../desktop/messages_api.py)和[消息页验收](../../../../tests/electron_messages_smoke.cjs)。

下列行为于 2026-11-23 在开发分支的隔离 Electron 窗口复核，使用合成消息和本机协议替身。

- 在首页点群或发送者，第一次突出同一 ID，再点才应用筛选。两类条件可以叠加，清除后恢复跨群记录。截图排查先辨认当前是首页、关键词结果还是同群历史上下文。[消息视图](../../../../desktop/renderer/messages.js)
- 关键词命中片段由 Python 产生，renderer 按纯文本高亮。点命中项进入同群上下文，“返回关键词消息”回到原结果页。在上下文修改筛选时，回到关键词视图、失效旧定位请求并重置分页，自动刷新应尊重当前阅读位置。
- 首页以单行显示长文，点击正文仍能读到末尾。图片单元格分别呈现处理状态、已有识别结果和是否纳入摘要，多图消息按图读取对应字段。验收包含同名发送者、长文本图片、完整可见行数和定位返回，阈值以该窗口的合成夹具为准。[Electron 消息验收](../../../../tests/electron_messages_smoke.cjs)

## 旧 Tk 与共用业务的历史经验

以下保留 0.9.9—1.0.5 的已验证流程；涉及具体 Tk 控件和当时启动器的步骤，仅在修改旧界面或追查对应历史问题时使用。

## 进程与扫码

当前入口约定更新于2026-10-19：主EXE通过本项目独立Conda环境启动，Conda包装PID可能与实际Python PID不同；核对实际解释器、父子进程关系与创建时间，不将包装PID直接当成服务Python PID。清理针对本窗口持有的Popen树；强制重启按明确NapCat安装目录和目标账号处理，保留普通QQ及其它安装实例。历史Windows venv启动器也曾出现包装PID与服务PID不同，其历史验收不能替代当前Conda链路验证。`ECONNREFUSED :6700` 先表示接收端不可连接，不能直接归因为QQ掉线。

GUI和协议操作共用 `napcat.resolve_dir()`。二维码监视在操作前固定时间基线，使用 `qr_gen` 丢弃旧线程事件；图片未写完或展示失败不推进shown mtime，同一码后续重试。只有目标账号本次的新消息确认完成，不能由“连接成功”先关码。

首次待配置提示使用已保存账号与共用目录解析结果；输入框草稿、共享启动脚本存在都不代表个人配置齐全。实际连接、掉线和扫码状态优先于待配置提示，状态刷新不得替用户启动或保存。2026-10-20在独立Conda环境/Python3.13.16中通过 `tests/test_gui_feedback.py`（20项）、`tests/test_gui.py` 和 `tests/test_service_recovery.py`（17项）；测试使用隔离资料与模拟协议/进程，包含真实Tk控件，不代表生产GUI/EXE启动或真实QQ业务已验收。证据：`data/diagnostics/manual-install-20261020/test-results.yaml` 及同目录原始日志。

服务退出0/2、用户停止、关闭与重启中的预期退出不触发有限恢复；恢复不保存编辑框草稿。协议群同步与断线监视Task须在Store关闭前取消并等待。

- 2026-10-13 实际隔离Tk/服务恢复、收消息和停止：`data/diagnostics/v0.9.4.1/service-e2e.json`。
- 2026-10-15 模拟协议/进程与实际Tk回归：`tests/test_service_recovery.py`、`test_napcat_restart.py`、`test_login.py`、`test_connection.py`、`test_gui.py`。不等于再次真实手机扫码。
- 2026-10-12历史两次服务退出码1的触发源仍未确认。保留 `data/logs/{gui,service,service-output,service-fault}.log` 排查；底层exit或外部结束可能无Python栈，不能把恢复机制通过当作历史根因已查明。

## 语音朗读（1.0.4 起步，1.0.5 修复「有时候没声音」，真实 SAPI + 真实界面端到端验证）

SAPI5 由 `src/msgx/tts.py` 通过 **IDispatch 自动化接口按方法名**驱动（`GetIDsOfNames` → `Invoke`），不新增 pywin32／pyttsx3 依赖。**绝不手算 ISpVoice 的 vtable 索引**：索引取决于继承链（IUnknown 3 + ISpNotifySource 7 + ISpEventSource 3，之后才是 ISpVoice），算错一格的表现是「调用返回成功、但一声不出」。1.0.4 首版把 Speak 写到 20 号槽（实为 GetRate），整篇 0.6 秒就"读完"，用户看到的就是「点朗读全文没声音、双击段落没反应」。按名字解析实测：Speak=12／Status=1／Rate=5／Volume=6。

`ISpVoice::Pause` **是粘性的**（1.0.5 踩到）：暂停后 `Speak` 只把文本排进队列，`RunningState` 永远停在 **0**（既不发声也不结束），不解 `Resume` 就再也读不出声。表现为「有时候点了没声音」且不报错——因为 0 既不是 DONE(1) 也不是错误。所以：**每次开读前必须 `voice.stop()` + `voice.resume()`**；把「入队后迟迟不进入 SPEAKING」当超时故障处理（`STALL_SECONDS`），超时先重建语音对象重试一次，仍不行才报不可用。`RunningState` 的完整取值：0=已入队未发声、1=读完、2=正在说、3=读完且队列空（过渡值，可当 DONE）。

朗读线程按**代**隔离：每代独占自己的命令队列 + 停止信号（`tts._Generation`）。不要共用一个 `self._cmds` —— 旧线程若卡在 COM 调用里没及时退出，会和新线程轮流抢命令，表现同样是「有时候没声音」。`close()` 超时也不要复用旧队列。

x64 上三个必踩的坑：
- `SysAllocString` 不声明 `restype = c_void_p` 会按 32 位 int 返回，BSTR 指针高位被截断 → access violation（崩溃地址形如 `0xFFFFFFFF...`）。
- `DISPPARAMS.rgvarg` 必须**逆序**存放（`rgvarg[0]` 对应最后一个实参）；正序传会让 BSTR 指针被当成 flags。
- `Status` 每次都返回新的自动化对象，读完必须 `Release`，否则引用计数只涨不落。

- COM 为 STA：`SapiVoice` 的创建、Speak、Pause、Release 全在 `Narrator` 的后台线程里；主线程只往命令队列投递 play／pause／resume／stop／rate，事件经 `events.put` 回主线程。跨线程直接调同一个 voice 对象会崩或静默失效。
- 暂停期间不能因为「状态是 0」触发卡死超时，也不能把暂停时长算进该段的朗读预算（恢复时重置计时起点），否则暂停超过阈值会被误判成引擎故障。
- 分段偏移取**渲染后的 Tk 正文**（`report_text.get`），与批注同样按字符偏移换算 `1.0 + N chars`；用 Markdown 原文会因标题号、`**`、列表符号被清理而高亮错位。单行超过 440 字才按句切。
- 段完成后才推进下一段，且段启动后 0.2 秒内不判定完成 —— 异步 Speak 起步瞬间 RunningState 仍是上一段的 DONE，过早起判会跳段。
- 双击正文从被点那段开始读；`_narrate_from_click` 必须在坐标落空时回退到**最近的一段**，不能直接 return（否则用户点空白处会「没反应」）。`state="disabled"` 的 Text 仍会派发 `<Double-Button-1>`，Widget 级绑定优先于类绑定，不受禁用影响。
- 切换摘要、关闭窗口调用 stop；停止用空串 + `SVSFPurgeBeforeSpeak` 清空发声队列，不是等读完。语速档位存偏好 `tts.rate`（数值，不是文案），播放中改档即时下发。
- 引擎不可用的判据是 `SapiVoice.create` 返回 None（内部已捕获 OSError／AttributeError／ValueError）。界面此时只禁用暂停／停止并说明原因，**「朗读全文」要留着**——再点一次会重建引擎，把三个按钮全禁等于把用户锁死在失败态。
- **怎么验证「真的在发声」而不靠耳朵**：把音量设 0 再 speak —— 静音但合成时钟照走，能读到 `SRS_SPEAKING(2)` 就证明 Speak 真的启动了（`test_tts` 的回归守卫）；真实出声另用计时判据，一句 20+ 字必须 > 1 秒，否则说明调用空转。
- **粘性暂停的回归守卫**必须用「暂停→停止→再读，且把 `STALL_SECONDS` 调到很大」：否则超时自愈会替实现兜底，测试照样通过却抓不到缺 `Resume` 的 bug。写完要反向验证一次（临时删掉 `Resume`，测试必须失败）。


## 批注、阅读与反馈

1.0.3（2026-11-03，隔离Tk定向验证）：关键词单击进入固定历史上下文，序号使旧结果失效；自动恢复关键词选择不能再次跳转或清空顶表位置，返回实时/切换筛选才退出。群操作独立页签的预览不发送，确认窗口显示完整账号/正文/名单且默认按钮禁用，勾选核对后确认；关闭/取消不提交。外部操作契约见项目 `msgx-group-operations`。

1.0.5（2026-11-08）：群发确认窗改为**逐群勾选**，候选群默认一个都不选（不能用「全部统计群」当默认值），勾选数实时反映到「确认发送至 N 个群」；勾选结果存本地偏好 `broadcast_groups`，下次预览只恢复仍在候选名单里的群。界面必须把**勾选的群号列表**随确认请求一起提交（`groups`），而**服务端必须拒绝空选择**——只在前端置灰不够，否则旧客户端或重放请求会把消息发给全部统计群。服务端按勾选收窄后，逐群校验用的是收窄后的名单（仍要求群存在且群名未变），不再对整份统计群做全等比较。42 个群实测：弹窗 780×700，列表可滚动，确认按钮不被挤出窗口。

1.0.2（2026-10-31，完整41组通过，含8项主题、25项实时Tk；随后27项界面反馈复验通过）：深浅主题使用 `ui/theme.py` 的共同颜色与控件/图表适配，选择立即局部保存 `ui.theme`，缺省dark、已保存选择优先。应用自有弹窗也适配，系统原生文件/提示框仍由Windows决定。图片API记录绿底不等于成功，纯OCR/等待不绿，本人/回复红字保留。证据目录 `data/diagnostics/v1.0.2/`；真实Tk回归、静态元数据与生产窗口验收分别报告。

Windows的ScrolledText原生滚动条可能保留白底；统一外观时仅一次替换为ttk并保留双向滚动绑定，深浅切换不重复重建。Canvas固定yscrollincrement会使滚动终点按步长对齐而遗留底部内容；需用小窗实际滚到底的断言验证，不能放宽布局测试。当前8项主题与8项消费图表用例、六张合成截图已验证上述条件。

1.0.1（2026-10-31，4项勾选样式与完整39组隔离回归通过）：`gui.py`保留clam主题，在主题初始化后调用`ui/check_style.py`统一替换全局TCheckbutton的indicator。选中为勾号，保留原标签/焦点/键盘行为及disabled/active/pressed状态；图像按DPI生成，由root持有引用。不要为改勾号更换整套主题或逐页面复制样式。`tests/test_check_style.py`覆盖实际Tk图形与控件状态，不代表生产窗口点击已验收。

保存返回False可表示仍在后台等待锁。只有真实落库成功才执行切换/关闭的继续动作；失败保留文章与草稿。读回批注携带文章身份和请求序号，旧结果不能覆盖新内容。

坐标与内容版本关联。Tk对emoji的字符索引可能不同于Python切片，恢复时核对选中文字。HTML丢失时从 `summaries.content` 读取；不得为了阅读重新生成。

- 2026-10-15 实际SQLite写锁与Tk交互验证：`tests/test_reader_review_gui.py`，记录在 `data/diagnostics/v0.9.9/ui/reader-after.log`。锁等待期间界面响应，失败保留草稿。
- 保存配置、失败、取消和忙碌反馈：`tests/test_gui_feedback.py`；证据为同目录 `feedback-after.log`。本次技能整理未再次运行这些业务测试。
