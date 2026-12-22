// 从项目 Conda 环境运行，使用合成资料检查实际 Electron、IPC 和接收进程。
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const net = require('node:net')
const { spawn, execFileSync } = require('node:child_process')

const os = require('node:os')
const { readdirSync, existsSync } = require('node:fs')
const { spawnSync } = require('node:child_process')
const [major, minor] = process.versions.node.split('.').map(Number)
if (major < 22 || (major === 22 && minor < 12)) {
  const nvm = process.env.NVM_HOME || path.join(process.env.LOCALAPPDATA || '', 'nvm')
  const candidates = existsSync(nvm) ? readdirSync(nvm).filter(v => /^v\d+\.\d+\.\d+$/.test(v))
    .sort((a, b) => b.localeCompare(a, 'en', { numeric: true })) : []
  const selected = candidates.find(v => {
    const [m, n] = v.slice(1).split('.').map(Number)
    return (m > 22 || (m === 22 && n >= 12)) && existsSync(path.join(nvm, v, 'node.exe'))
  })
  if (!selected) throw new Error('Electron 验收需要 Node.js 22.12 或以上版本。')
  const child = spawnSync(path.join(nvm, selected, 'node.exe'), [...process.execArgv, ...process.argv.slice(1)], { stdio: 'inherit' })
  if (child.error) throw child.error
  process.exit(child.status ?? 1)
}

const root = path.resolve(__dirname, '..')
const desktop = path.join(root, 'desktop')
const runtime = path.join(desktop, 'node_modules', 'electron', 'dist', 'msgx-desktop.exe')
const python = path.join(process.env.CONDA_PREFIX || '', 'python.exe')
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))

async function port() {
  const server = net.createServer()
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve))
  const assigned = server.address().port
  await new Promise(resolve => server.close(resolve))
  return assigned
}

async function wait(check, label, attempts = 160) {
  for (let i = 0; i < attempts; i++) {
    const value = await check()
    if (value) return value
    await pause(150)
  }
  throw new Error(label)
}

async function run() {
  const diagnostics = process.argv.includes('--screenshots') ? path.join(root, 'data', 'diagnostics') : os.tmpdir()
  await fs.mkdir(diagnostics, { recursive: true })
  const isolated = await fs.mkdtemp(path.join(diagnostics, 'electron-smoke-'))
  let passed = false
  const env = { ...process.env, MSGX_ROOT: isolated, MSGX_DESKTOP_PYTHON: python,
    PYTHONPATH: path.join(root, 'src'), PYTHONUTF8: '1', PYTHONNOUSERSITE: '1',
    DEEPSEEK_API_KEY: '', OPENAI_API_KEY: '' }
  console.log('隔离验收目录：' + isolated)
  for (const key of Object.keys(env)) {
    if (/(_API_KEY|_ACCESS_TOKEN|_ADMIN_KEY|_PROXY)$/i.test(key) || ['MSGX_PREFS','MSGX_CONFIG','MSGX_PROGRAM_RESOURCES','ELECTRON_RUN_AS_NODE'].includes(key)) delete env[key]
  }
  env.NO_PROXY = '127.0.0.1,localhost'
  execFileSync(python, ['-s', path.join(__dirname, 'electron_reader_fixture.py'), isolated], { env, stdio: 'inherit' })
  const serviceLog = path.join(isolated, 'data', 'logs', 'service.log')
  const napcatLog = path.join(isolated, 'data', 'logs', 'napcat.log')
  await fs.appendFile(serviceLog, Array.from({ length: 120 }, (_, i) =>
    '2026-11-14 05:01:00 INFO    msgx 验收日志第 ' + (i + 1) + ' 行\n').join(''))
  await fs.writeFile(napcatLog, '2026-11-14 05:02:00 隔离协议端验收日志\n')
  const ws = await port()
  const http = await port()
  await fs.writeFile(path.join(isolated, 'config.yaml'), [
    'onebot:', '  host: 127.0.0.1', '  ws_port: ' + ws, '  http_port: ' + http,
    'llm:', '  enabled: false', 'billing:', '  platform_enabled: false',
    ...(process.argv.includes('--groups-only') ? [] : ['filters:', '  min_text_length: 9']),
    'watchdog:', '  enabled: false', 'napcat:', '  account: "100001"', '  dir: isolated-napcat',
    'api:', '  provider: "Electron fixture"', '  base_url: https://electron-fixture.invalid/v1',
    '  model: fixture-model'
  ].join('\n'))
  if (process.argv.includes('--groups-only')) {
    await fs.mkdir(path.join(isolated, '.ui'), { recursive: true })
    await fs.writeFile(path.join(isolated, '.ui', 'preferences.yaml'),
      'qq_account: "100001"\ngroups: ["90001", "90002"]\n', { flag: 'wx' })
  }
  const gui = spawn(runtime, [desktop, '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0'], {
    env, cwd: root, windowsHide: false, stdio: ['ignore', 'ignore', 'pipe'],
  })
  let startup = ''
  gui.stderr.setEncoding('utf8').on('data', value => { startup += value })
  const exited = new Promise(resolve => gui.once('exit', resolve))
  let socket
  let protocol
  let evaluate
  try {
    const address = await wait(async () => {
      if (gui.exitCode != null || gui.signalCode) throw Error('隔离窗口提前退出：' + (gui.exitCode ?? gui.signalCode) + '\n' + startup.slice(-1500))
      const marker = path.join(isolated, '.ui', 'electron', 'DevToolsActivePort')
      const value = await fs.readFile(marker, 'utf8').catch(() => '')
      return value.split('\n')[0].trim()
    }, '未取得 Electron 验收调试端口：' + isolated, 400)
    const page = await wait(async () => {
      const pages = await (await fetch('http://127.0.0.1:' + address + '/json/list')).json()
      return pages.find(item => item.url === 'msgx://app/index.html')
    }, '界面未加载：' + startup)
    socket = new WebSocket(page.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, { once: true })
      socket.addEventListener('error', reject, { once: true })
    })
    let id = 0
    const pending = new Map()
    socket.addEventListener('message', event => {
      const result = JSON.parse(event.data)
      const resolve = pending.get(result.id)
      if (resolve) { pending.delete(result.id); resolve(result) }
    })
    socket.addEventListener('close', () => {
      for (const resolve of pending.values()) resolve({ error: { message: '隔离窗口的调试连接已关闭' } })
      pending.clear()
    })
    const send = (method, params = {}, sessionId) => new Promise(resolve => {
      if (socket.readyState !== WebSocket.OPEN) return resolve({ error: { message: '隔离窗口未连接' } })
      const key = ++id
      pending.set(key, resolve)
      socket.send(JSON.stringify({ id: key, method, params, sessionId }))
    })
    evaluate = async expression => {
      const response = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
      assert.ok(!response.error, JSON.stringify(response.error))
      const { result, exceptionDetails } = response.result
      if (exceptionDetails) throw new Error(result.description || exceptionDetails.text)
      return result.value
    }
    // 独立来源的报告不向应用页面开放 DOM；验收通过隔离 Electron 实例的 DevTools 检查真实子帧。
    async function frameValue(kind, expression) {
      const prefix = 'msgx://report/' + kind + '/id-'
      const {result:targets} = await send('Target.getTargets')
      const target = targets.targetInfos.find(t=>t.type==='iframe' && t.url.startsWith(prefix))
      let sessionId, contextId
      try {
        if (target) {
          const attached = await send('Target.attachToTarget',{targetId:target.targetId,flatten:true})
          sessionId = attached.result?.sessionId
          if (!sessionId) return null
        } else {
          const tree = await send('Page.getFrameTree')
          const child = tree.result?.frameTree.childFrames?.find(f=>f.frame.url.startsWith(prefix))
          if (!child) return null
          const world = await send('Page.createIsolatedWorld',{frameId:child.frame.id,worldName:'reader-test'})
          contextId = world.result?.executionContextId
          if (!contextId) return null
        }
        const res = await send('Runtime.evaluate',{expression,contextId,returnByValue:true},sessionId)
        return res.result?.result?.value
      } finally {
        if (sessionId) await send('Target.detachFromTarget',{sessionId})
      }
    }
    const light = state => wait(
      () => evaluate(`document.querySelector('[data-page="status"] .service-light')?.dataset.state === '${state}'`),
      '运行状态提示灯未切换到 ' + state,
    )
    async function capture(filename) {
      if (!process.argv.includes('--screenshots')) return
      const shot = await send('Page.captureScreenshot', { format: 'png' })
      await fs.writeFile(path.join(isolated, filename), Buffer.from(shot.result.data, 'base64'))
    }
    await wait(() => evaluate("document.querySelectorAll('#navigation button').length === 6"), '主导航未构建')
    const absent = 'msgx://app/missing/resource.png'
    let missingStatus
    const inspectResource = event => {
      const packet = JSON.parse(event.data)
      if (packet.method === 'Network.responseReceived' && packet.params.response.url === absent) {
        missingStatus = packet.params.response.status
      }
    }
    await send('Network.enable')
    socket.addEventListener('message', inspectResource)
    try {
      await evaluate("(new Image()).src='msgx://app/missing/resource.png'")
      await wait(() => missingStatus, '未收到缺失资源的响应状态')
      assert.equal(missingStatus, 404)
    } finally {
      socket.removeEventListener('message', inspectResource)
    }
    assert.equal(await evaluate("window.msgx.call('settings.api.import', {path:'unselected.yaml'}).then(()=>false,()=>true)"), true)
    async function closeWindow() {
      // 使用窗口自己的保存和关停握手。只有进程实际正常退出才算通过。
      void evaluate("window.msgx.call('desktop.requestClose')").catch(() => {})
      let deadline
      try {
        const code = await Promise.race([exited, new Promise((_, reject) => {
          deadline = setTimeout(() => reject(Error('隔离窗口在 20 秒内未退出')), 20000)
        })])
        assert.equal(code, 0, '隔离窗口非正常退出')
      } finally { clearTimeout(deadline) }
    }
    const checkReader = () => require('./electron_reader_smoke.cjs')(
      evaluate, capture, frameValue, text => send('Input.insertText', {text}))
    if (process.argv.includes('--reader-only') || process.argv.includes('--groups-only')) {
      await evaluate("window.msgx.call('status.start')")
      await wait(() => evaluate("window.msgx.call('status.read').then(s=>s.health?.ok)"), '隔离接收服务未就绪')
      console.log(process.argv.includes('--groups-only')
        ? await require('./electron_group_leave_smoke.cjs')(evaluate, capture, ws, wait)
        : await checkReader())
      await evaluate("window.msgx.call('status.stop')")
      await wait(() => evaluate("window.msgx.call('status.read').then(s=>!s.serviceRunning)"), '隔离服务未退出')
      await closeWindow()
      passed = true
      return
    }
    assert.equal(await evaluate("window.msgx.call('desktop.update.status').then(s => s.phase)"), 'unavailable')
    const shellSizes = () => evaluate(`(() => {
      const size = (selector, axis) => document.querySelector(selector).getBoundingClientRect()[axis]
      const menu = document.querySelector('.menu-trigger')
      const light = document.querySelector('.service-light').getBoundingClientRect()
      const statusIcon = document.querySelector('[data-page=status] svg').getBoundingClientRect()
      return {
        titleHeight: size('.title-bar', 'height'),
        menuWidth: menu.getBoundingClientRect().width, menuHeight: menu.getBoundingClientRect().height,
        menuText: getComputedStyle(menu).fontSize, menuGap: getComputedStyle(menu.closest('.title-controls')).columnGap,
        railWidth: size('.activity-bar', 'width'), iconWidth: statusIcon.width,
        lightClear: light.left > statusIcon.right,
      }
    })()`)
    const shell = { titleHeight: 44, menuWidth: 54, menuHeight: 34, menuText: '16px', menuGap: '6px',
      railWidth: 60, iconWidth: 24, lightClear: true }
    assert.deepEqual(await shellSizes(), shell)
    assert.ok(await evaluate(`(() => {
      const overlay = navigator.windowControlsOverlay.getTitlebarAreaRect()
      const title = document.querySelector('.title-bar').getBoundingClientRect()
      const tools = document.querySelector('.window-tools').getBoundingClientRect()
      return overlay.height > 0 && title.height >= overlay.height && tools.right < overlay.right
    })()`), '顶栏按钮应避开系统窗口控制区')
    await send('Emulation.setDeviceMetricsOverride', { width: 820, height: 590, deviceScaleFactor: 1.25, mobile: false })
    assert.deepEqual(await shellSizes(), { ...shell, railWidth: 54 })
    await capture('shell-820-125.png')
    await send('Emulation.clearDeviceMetricsOverride')
    await wait(() => evaluate("document.querySelector('#inspector-title').textContent === '接收概览'"), '运行状态未挂载摘要侧栏')
    await light('idle')
    const activeLog = 'document.querySelector(".status-console .log:not([hidden])")'
    const atEnd = `(() => {
      const log = ${activeLog}
      return log.scrollHeight > log.clientHeight && log.scrollHeight - log.scrollTop - log.clientHeight < 2
    })()`
    assert.ok(await evaluate("!!document.querySelector('.home-feed .msgx-current') && !document.querySelector('#page-status .status-console')"))
    assert.ok(await evaluate("!!document.querySelector('#inspector-content .metrics')"))
    await capture('light-idle.png')
    assert.equal(await evaluate("navigator.windowControlsOverlay.visible"), true)
    await evaluate("[...document.querySelectorAll('.menu-trigger')].find(b => b.textContent === '视图').click()")
    assert.equal(await evaluate("document.querySelector('.menu-trigger[aria-expanded=true]').textContent"), '视图')
    await evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
    assert.equal(await evaluate("document.querySelector('.menu-trigger[aria-expanded=true]') === null"), true)
    assert.equal(await evaluate('typeof require'), 'undefined')
    const versionFile = await fs.readFile(path.join(root, 'src/msgx/__init__.py'), 'utf8')
    assert.equal(await evaluate("window.msgx.call('desktop.bootstrap').then(s => s.version)"),
      versionFile.match(/^__version__ = "([^"]+)"/m)[1])
    // 用现有服务入口在隔离端口启动，随后走实际消息入库和在线消息列表。
    await wait(() => evaluate("document.querySelector('.service-switch:not(:disabled)')?.title === '启动服务'"), '绿色电源键未就绪')
    assert(await evaluate("!!document.querySelector('.service-switch svg') && getComputedStyle(document.querySelector('.service-switch')).borderRadius === '50%'"))
    await capture('power-start.png')
    assert.equal(await evaluate("document.querySelector('.service-switch').getAttribute('aria-checked')"), 'false')
    assert.equal(await evaluate("getComputedStyle(document.querySelector('.service-switch')).backgroundColor"), 'rgb(21, 113, 72)')
    assert(await evaluate("!!document.querySelector('.service-restart svg') && !document.querySelector('.status-commandbar').textContent.includes('重新扫码')"))
    await evaluate("document.querySelector('.service-switch').click()")
    await wait(() => evaluate("window.msgx.call('status.read').then(s => !!s.health.ok)"), '接收服务未就绪')
    await wait(() => evaluate("!!document.querySelector('.status-summary-heading .summary-failure-light')"), '摘要失败灯未出现在报告标题旁')
    assert.equal(await evaluate("document.querySelector('.summary-retry').closest('li').querySelector('strong').textContent"), '日报')
    assert.equal(await evaluate("document.querySelector('.summary-retry button').textContent"), '确认补生成')
    assert.ok(await evaluate("document.querySelector('.summary-retry').textContent.includes('密钥认证失败')"))
    const waitingReports = await evaluate(`[...document.querySelectorAll('.summary-queue')].map(group => ({
      text: group.textContent, dates: [...group.querySelectorAll('.status-summary-period')].map(row => row.textContent),
      buttons: group.querySelectorAll('button').length,
    }))`)
    assert.equal(waitingReports.length, 1, '同一原因等待的补报应归在一起')
    const [queue] = waitingReports
    assert.match(queue.text, /等待生成 · 2 份.*预算.*21\.31.*10\.00.*北京时间/)
    assert.equal(new Set(queue.dates).size, 2, '两份日报的日期都应在首页可见')
    assert.ok(queue.dates.every(day => /^\d{4}-\d{2}-\d{2} — \d{4}-\d{2}-\d{2}$/.test(day)))
    assert.equal(queue.buttons, 0, '已确认任务不用重复点击')
    const polling = await evaluate(`(() => {
      const row = document.querySelector('.summary-poll')
      return row && [row.textContent, row.querySelectorAll('button,.summary-failure-light').length]
    })()`)
    assert.match(polling[0], /已受理，等待取回.*服务端仍在生成.*预计下次查询/)
    assert.equal(polling[1], 0, '已受理的查询等待不提供重新生成按钮')
    assert.match(await evaluate("document.querySelector('.summary-retry small').textContent"), /^\d{4}-\d{2}-\d{2} — \d{4}-\d{2}-\d{2}$/)
    assert.equal(await evaluate("document.querySelector('.status-summary').textContent.includes('隔离请求失败示例')"), false)
    const missingRow = "[...document.querySelectorAll('.summary-retry')].find(r=>r.textContent.includes('服务端找不到原响应'))"
    const oldRow = "[...document.querySelectorAll('.summary-retry')].find(r=>r.textContent.includes('旧记录提示 HTTP 404'))"
    const failedRow = "[...document.querySelectorAll('.summary-retry')].find(r=>r.textContent.includes('server_error'))"
    assert.deepEqual(await evaluate(`[...${failedRow}.querySelectorAll('button')].map(b=>b.textContent)`), ['重新生成日报'])
    assert.ok(!await evaluate(failedRow + ".textContent.includes('输出额度')"))
    await evaluate(failedRow + ".querySelector('button').click()")
    await wait(() => evaluate("document.querySelector('.action-confirm[open] p')?.textContent.includes('server_error')"),
      '服务端已失败的请求应说明终态并单独确认')
    await evaluate("document.querySelector('.action-confirm .confirm-no').click()")
    await wait(() => evaluate("!document.querySelector('.action-confirm[open]')"), '取消终态重生成失败')
    assert.deepEqual(await evaluate(`[...${oldRow}.querySelectorAll('button')].map(b=>b.textContent)`), ['查询原结果'])
    assert.deepEqual(await evaluate(`[...${missingRow}.querySelectorAll('button')].map(b=>b.textContent)`), ['查询原结果', '重新生成日报'])
    const missingJob = await evaluate("window.msgx.call('status.read').then(s=>s.health.summary_schedule.failures.find(j=>j.recovery_action==='missing'))")
    const clickRegenerate = () => evaluate(missingRow + ".querySelectorAll('button')[1].click(); true")
    await clickRegenerate()
    await wait(() => evaluate("!!document.querySelector('.action-confirm[open]')"), '重新生成须单独确认')
    const confirmText = await evaluate("document.querySelector('.action-confirm p').textContent")
    assert.ok(confirmText.includes(missingJob.start_date) && confirmText.includes('再次计费'))
    await evaluate("document.querySelector('.action-confirm .confirm-no').click()")
    await wait(() => evaluate("!document.querySelector('.action-confirm[open]')"), '取消未关闭对话框')
    assert.equal(await evaluate("window.msgx.call('status.read').then(s=>s.health.summary_schedule.failures.find(j=>j.recovery_action==='missing').updated_at)"),
      missingJob.updated_at)
    await clickRegenerate()
    await evaluate("document.querySelector('.action-confirm .confirm-yes').click()")
    await wait(() => evaluate(`window.msgx.call('status.read').then(s=>s.health.summary_schedule.failures.some(j=>j.start_date===${JSON.stringify(missingJob.start_date)} && j.state==='pending'))`),
      '确认后未按所选日期进入待生成队列')
    await evaluate("document.querySelector('[data-page=logs]').click()")
    await wait(() => evaluate("document.querySelector('.status-console .log')?.textContent.includes('模拟')"), '验收日志未加载')
    await wait(() => evaluate(atEnd), '打开日志时应定位到最后一屏')
    assert.ok(await evaluate(`(() => {
      const log = document.querySelector('.status-console .log')
      const has = (tone, text) => [...log.querySelectorAll('[data-tone=' + tone + ']')].some(s => s.textContent.includes(text))
      return has('pending', 'HTTP 200') && has('success', 'API 请求成功') &&
        has('pending', 'BackgroundResponsePending') && has('pending', '后台结果待取回') &&
        has('failure', 'LLM 请求最终失败') && log.textContent.includes('正文中含有') &&
        ![...log.querySelectorAll('[data-tone]')].some(s => s.textContent.includes('正文中含有'))
    })()`), '日志蓝绿红状态与正文边界不正确')
    assert.deepEqual(await evaluate("[...document.querySelector('select[aria-label=日志来源]').options].map(o => o.text)"),
      ['服务日志', '协议端日志', '服务原始输出'])
    const selectLog = source => evaluate(`(() => {
      const selector = document.querySelector('select[aria-label=日志来源]')
      selector.value = '${source}'
      selector.dispatchEvent(new Event('change'))
    })()`)
    await selectLog('napcat')
    await wait(() => evaluate(`${activeLog}.textContent.includes('隔离协议端验收日志')`), '协议端日志未出现')
    assert.equal(await evaluate(`${activeLog}.textContent.includes('验收日志第 120 行')`), false)
    await selectLog('service')
    await wait(() => evaluate(atEnd), '切回服务日志未定位末尾')

    // 用窄窗和滚轮复现整页卷走的场景，同时验证历史位置与手动刷新。
    await send('Emulation.setDeviceMetricsOverride', { width: 900, height: 590, deviceScaleFactor: 1, mobile: false })
    const top = 'document.querySelector(".status-console-bar").getBoundingClientRect().top'
    const originalY = await evaluate(top)
    await evaluate(`${activeLog}.scrollTop = 0`)
    await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: 200, y: 360, deltaX: 0, deltaY: 480 })
    await wait(() => evaluate(`${activeLog}.scrollTop > 10`), '滚轮未滚动日志内容')
    const historyTop = await evaluate(`${activeLog}.scrollTop`)
    await fs.appendFile(serviceLog, '2026-11-14 05:03:00 INFO    msgx 验收新增日志\n')
    await wait(() => evaluate(`${activeLog}.textContent.includes('验收新增日志')`), '自动刷新未读到追加日志')
    assert.equal(await evaluate(`${activeLog}.scrollTop`), historyTop)
    assert.equal(await evaluate(top), originalY)
    assert.equal(await evaluate("document.querySelector('#pages').scrollTop"), 0)
    await evaluate("[...document.querySelectorAll('.status-console-bar button')].find(b => b.textContent === '刷新日志').click()")
    await wait(() => evaluate(atEnd), '手动刷新未回到最新')
    await fs.appendFile(serviceLog, '2026-11-14 05:03:01 INFO    msgx 验收贴底跟随\n')
    await wait(() => evaluate(`${activeLog}.textContent.includes('验收贴底跟随') && ${atEnd}`), '贴底时未跟随最新')
    await send('Emulation.clearDeviceMetricsOverride')
    await capture('logs.png')
    console.log('两种日志切换、最新定位、滚轮固定顶部与保留历史位置通过')
    const response = await fetch('http://127.0.0.1:' + http + '/inject', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ post_type: 'message', message_type: 'group', self_id: 100001,
        group_id: 90001, user_id: 100002, message_id: 888, time: Math.trunc(Date.now() / 1000),
        sender: { nickname: '隔离发送者' }, message: [{ type: 'text', data: { text: 'Electron 实时验收入库' } }] }),
    })
    assert.equal(response.status, 200)
    assert.equal((await response.json()).results[0].ok, true)
    for (const [group,user,id] of [[90002,100002,889],[90001,100003,890],[90002,100003,891]]) {
      const insert = await fetch('http://127.0.0.1:' + http + '/inject', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({post_type:'message',message_type:'group',self_id:100001,group_id:group,user_id:user,
          message_id:id,time:Math.trunc(Date.now()/1000)-60-id%10,sender:{nickname:'隔离发送者'},
          message:[{type:'text',data:{text:'同名与跨群筛选验收 '+id}}]})})
      assert.equal((await insert.json()).results[0].ok,true)
    }
    await evaluate("document.querySelector('[data-page=status]').click()")
    await wait(() => evaluate("document.querySelector('.home-feed')?.textContent.includes('Electron 实时验收入库')"), '主页实时消息未显示')
    console.log('实际接收进程、隔离入库和消息页面通过')
    // 模拟协议连接与断开，检查顶层提示灯能跨页面更新。
    protocol = new WebSocket('ws://127.0.0.1:' + ws + '/onebot/ws', {
      headers: { 'X-Self-ID': '100001' },
    })
    await new Promise((resolve, reject) => {
      protocol.addEventListener('open', resolve, { once: true })
      protocol.addEventListener('error', () => reject(new Error('隔离协议连接失败')), { once: true })
    })
    await light('healthy')
    await capture('light-healthy.png')
    protocol.close()
    await light('fault')
    await capture('light-fault.png')
    await evaluate("[...document.querySelectorAll('.msgx-current tbody button')].find(b => b.textContent.includes('Electron 实时验收入库')).click()")
    await wait(() => evaluate("document.querySelector('#inspector-content').textContent.includes('Electron 实时验收入库')"), '消息详情未显示')
    await evaluate("document.querySelector('#inspector-toggle').click()")
    assert.equal(await evaluate("document.querySelector('#inspector').hidden"), true)
    await evaluate("document.querySelector('#inspector-toggle').click()")
    assert.equal(await evaluate("document.querySelector('#inspector').hidden"), false)
    await capture('messages.png')
    await send('Emulation.setDeviceMetricsOverride', { width: 900, height: 640, deviceScaleFactor: 1, mobile: false })
    assert.equal(await evaluate("getComputedStyle(document.querySelector('#inspector')).position"), 'absolute')
    await capture('narrow.png')
    await send('Emulation.clearDeviceMetricsOverride')
    await evaluate("document.querySelector('[aria-label=后退]').click()")
    await wait(() => evaluate("!!document.querySelector('#page-logs .status-console')"), '后退未切回上一页日志')
    await evaluate("document.querySelector('[aria-label=前进]').click()")
    await wait(() => evaluate("document.querySelector('#inspector-title').textContent === '接收概览'"), '前进未切回消息页')
    console.log('标题栏、菜单、前进后退、详情切换与窄窗侧栏通过')
    console.log(await checkReader())
    assert.match(await fs.readFile(path.join(isolated, '.ui', 'preferences.yaml'), 'utf8'),
      /reader_kinds:\s*\r?\n- weekly\r?\n- monthly/)
    await capture('reader-filters.png')
    console.log(await require('./electron_settings_smoke.cjs')(evaluate, capture))
    console.log(await require('./electron_messages_smoke.cjs')(evaluate, capture, http))
    await evaluate("document.querySelector('[data-page=status]').click()")
    await wait(() => evaluate("document.querySelector('#inspector-content .metrics strong')?.textContent !== '—' && !!document.querySelector('#inspector-content .metrics strong')"), '运行状态未显示')
    await capture('status.png')
    await wait(() => evaluate("document.querySelector('.service-switch:not(:disabled)')?.title === '停止服务'"), '红色停止开关未就绪')
    assert.equal(await evaluate("getComputedStyle(document.querySelector('.service-switch')).backgroundColor"), 'rgb(170, 52, 68)')
    await evaluate("window.msgx.call('desktop.requestClose')")
    await wait(() => evaluate("!!document.querySelector('.action-confirm[open]')"), '关闭服务未弹出确认')
    assert.deepEqual(await evaluate("[...document.querySelectorAll('.action-confirm button')].map(b=>[b.textContent,getComputedStyle(b).backgroundColor])"),
      [['确认','rgb(25, 104, 62)'],['取消','rgb(148, 54, 68)']])
    assert.equal(await evaluate("document.activeElement.textContent"), '取消')
    await send('Input.dispatchKeyEvent', {type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27})
    await send('Input.dispatchKeyEvent', {type:'keyUp',key:'Escape',code:'Escape',windowsVirtualKeyCode:27})
    await wait(() => evaluate("!document.querySelector('.action-confirm[open]')"), 'Esc 未取消')
    await evaluate("document.querySelector('.service-switch').click()")
    await wait(() => evaluate("window.msgx.call('status.read').then(s => !s.serviceRunning)"), '接收服务未停止')
    await light('idle')
    console.log('运行状态提示灯白、绿、红、白切换通过')
    await closeWindow()
    passed = true
    console.log('隔离接收进程已停止，窗口已退出：' + isolated)
  } finally {
    protocol?.close()
    if (gui.exitCode == null) {
      if (evaluate) await Promise.race([evaluate("window.msgx.call('status.stop')").catch(() => {}), pause(2000)])
      gui.kill()
    }
    socket?.close()
    if (passed && !process.argv.includes('--screenshots') && path.dirname(isolated) === diagnostics) {
      await fs.rm(isolated, { recursive: true, force: true, maxRetries: 4, retryDelay: 150 })
    }
  }
}

let completed = false
process.once('beforeExit', () => {
  if (!completed && !process.exitCode) { console.error('Electron 验收提前结束'); process.exitCode = 1 }
})
run().then(() => {
  if (!process.argv.some(flag => flag === '--reader-only' || flag === '--groups-only')) {
    execFileSync(process.execPath, [...process.execArgv, __filename, ...process.argv.slice(2), '--groups-only'], { stdio: 'inherit' })
  }
  completed = true
}).catch(error => { console.error(error); process.exitCode = 1 })
