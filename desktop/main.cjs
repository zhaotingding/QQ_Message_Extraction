const { app, BrowserWindow, clipboard, dialog, ipcMain, Menu, nativeTheme, net, protocol, session, shell } = require('electron')
const { openReportLink } = require('./report-links.cjs')
const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')
const { pathToFileURL } = require('node:url')
const path = require('node:path')
const { msgxInstalled, msgxLocalUpdateTest = false, msgxLocalPreview = false, msgxTestFeed } = require('./package.json')

const entry = 'msgx://app/index.html'
const resources = path.join(__dirname, 'renderer')
// 重命名后的源码 Electron 在 Windows 也可能报告 isPackaged，安装器另写入分发标记。
const installed = app.isPackaged && msgxInstalled === true
const installerRestart = process.argv.includes('--updated')
let openSetup = installed && process.argv.includes('--msgx-open-setup')
// 安装包收集 installer 运行模块；源码版读取仓库根的同一实现。
const installerRoot = path.join(__dirname, installed ? 'installer' : '../installer')
const { createUpdates } = require(path.join(installerRoot, 'update.cjs'))
const { installedProfile } = require(path.join(installerRoot, 'installed-profile.cjs'))
const programRoot = installed ? process.resourcesPath : path.dirname(__dirname)
let profile
let profileError
if (installed) {
  try {
    profile = installedProfile(app, msgxLocalUpdateTest, programRoot)
  } catch (error) {
    profileError = error
  }
}
const dataRoot = profile?.root || process.env.MSGX_ROOT || programRoot
const configIndex = process.argv.indexOf('--msgx-config')
const configArgs = configIndex < 0 ? [] : ['--config', process.argv[configIndex + 1]]

// 数据根不同的验收实例有自己的 Electron 配置与单实例锁。
app.setName(msgxLocalUpdateTest ? '消息萃取（更新验收）' : '消息萃取')
if (!profileError) app.setPath('userData', path.resolve(dataRoot, '.ui', 'electron'))
protocol.registerSchemesAsPrivileged([{ scheme: 'msgx', privileges: {
  standard: true, secure: true, supportFetchAPI: true
} }])

let window
let child
let serial = 0
let stderr = ''
let closing = false
let closeAttempt = 0
let closeTimer
function armCloseTimeout() {
  clearTimeout(closeTimer)
  closeTimer = setTimeout(() => {
    closing = false
    updates.cancelRestart('界面未响应关闭请求。当前任务和窗口已保留。')
    dialog.showMessageBox(window, { type: 'warning', message: '关闭请求超时。当前任务和窗口已保留，可稍后再试。' })
  }, 10000)
}
let shutdown = false
let updates
const pending = new Map()
const picked = new Map()

function titleBar(theme) {
  const palette = theme === 'light'
    ? { color: '#ececec', symbolColor: '#242424' }
    : { color: '#242424', symbolColor: '#dedede' }
  return { ...palette, height: 44 }
}

function backend(action, payload = {}) {
  if (!child || child.exitCode !== null || !child.stdin.writable) {
    return Promise.reject(new Error(stderr.trim() || '桌面服务已退出。'))
  }
  return new Promise((resolve, reject) => {
    const id = ++serial
    pending.set(id, { resolve, reject })
    child.stdin.write(JSON.stringify({ id, action, payload }) + '\n', error => {
      if (error) {
        pending.delete(id)
        reject(error)
      }
    })
  })
}

function startBackend() {
  if (profileError) throw profileError
  const executable = installed
    ? path.join(programRoot, 'backend', 'msgx-backend.exe')
    : process.env.MSGX_DESKTOP_PYTHON
  if (!executable || !path.isAbsolute(executable)) {
    throw new Error('请通过项目 Conda 环境运行 python -s -m msgx.main gui。')
  }
  const args = installed ? ['bridge'] : ['-s', '-u', path.join(__dirname, 'bridge.py')]
  const env = { ...process.env }
  if (installed) {
    // 已安装后端从本机资料读取设置，从程序目录读取只读资源。
    delete env.PYTHONHOME
    delete env.PYTHONPATH
    Object.assign(env, { MSGX_ROOT: dataRoot, MSGX_PROGRAM_RESOURCES: programRoot, PYTHONUTF8: '1' })
  }
  child = spawn(executable, [...args, ...configArgs], {
    cwd: profile ? dataRoot : programRoot, env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe']
  })
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-4000) })
  child.stdin.on('error', () => {}) // 写入回调及退出事件负责通知待完成请求。
  const fail = error => {
    for (const request of pending.values()) request.reject(error)
    pending.clear()
  }
  child.on('error', fail)
  child.on('close', code => fail(new Error(stderr.trim() || '桌面服务退出（' + code + '）。')))
  createInterface({ input: child.stdout }).on('line', line => {
    let response
    try { response = JSON.parse(line) } catch {
      fail(new Error('桌面服务返回了无法读取的响应，请重试当前操作。'))
      return
    }
    const request = pending.get(response.id)
    if (!request) return
    pending.delete(response.id)
    if (response.ok) request.resolve(response.value)
    else request.reject(new Error(response.error))
  })
}

const filters = {
  api: [{ name: 'YAML 接口配置', extensions: ['yaml', 'yml'] }],
  icon: [{ name: '应用图标', extensions: ['png', 'ico'] }],
  qq: [{ name: 'QQ 程序', extensions: ['exe'] }]
}
const fileActions = {
  'settings.api.import': 'desktop.pickFile:api',
  'settings.api.export': 'desktop.saveFile:api',
  'settings.icon': 'desktop.pickFile:icon'
}

async function desktopCall(event, action, payload) {
  if (event.sender !== window.webContents || event.senderFrame?.url !== entry) {
    throw new Error('仅接受应用主窗口操作。')
  }
  if (typeof action !== 'string' || !payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('无效的桌面请求。')
  }
  if (action === 'desktop.update.status') return updates.status()
  if (action === 'desktop.update.check') return updates.check()
  if (action === 'desktop.update.install') return updates.updateAndRestart()
  if (action === 'desktop.setup.complete' && installed) {
    profile.completeSetup()
    openSetup = false
    return {}
  }
  if (action === 'desktop.copy') {
    clipboard.writeText(String(payload.text))
    return true
  }
  if (action === 'desktop.requestClose') {
    window.close()
    return
  }
  if (action === 'desktop.windowTheme') {
    nativeTheme.themeSource = payload.theme === 'light' ? 'light' : 'dark'
    window.setTitleBarOverlay(titleBar(payload.theme))
    return
  }
  if (action === 'desktop.edit') {
    const command = payload.command
    if (['copy', 'paste', 'selectAll'].includes(command)) event.sender[command]()
    return
  }
  if (action === 'desktop.about') {
    await dialog.showMessageBox(window, { title: '关于消息萃取', message: '消息萃取',
      detail: '版本 ' + String(payload.version) + ' · Electron ' + process.versions.electron })
    return
  }
  if (action === 'desktop.pickDirectory') {
    const result = await dialog.showOpenDialog(window, { properties: ['openDirectory'] })
    return result.canceled ? null : result.filePaths[0]
  }
  if (action === 'desktop.pickFile' || action === 'desktop.saveFile') {
    if (!Object.hasOwn(filters, payload.kind) || (action === 'desktop.saveFile' && payload.kind !== 'api')) {
      throw new Error('该文件类型不适用。')
    }
    const options = { filters: filters[payload.kind] }
    const result = action === 'desktop.pickFile'
      ? await dialog.showOpenDialog(window, { ...options, properties: ['openFile'] })
      : await dialog.showSaveDialog(window, { ...options, defaultPath: 'msgx-api.yaml' })
    const selected = result.canceled ? null : result.filePath || result.filePaths[0]
    picked.set(action + ':' + payload.kind, selected)
    return selected
  }
  if (['desktop.closePrompt', 'desktop.finishClose', 'desktop.cancelClose'].includes(action)) {
    if (!closing || payload.attempt !== closeAttempt) return false
    clearTimeout(closeTimer)
    if (action === 'desktop.closePrompt') {
      if (!payload.waiting) armCloseTimeout()
      return true
    }
  }
  if (action === 'desktop.finishClose') {
    if (!closing || shutdown) return
    shutdown = true
    const forUpdate = updates.status().phase === 'restarting'
    const proc = child
    let onExit
    try {
      if (forUpdate) {
        // 安装前还要等后端进程实际退出，避免 NSIS 替换仍被使用的文件。
        const exited = new Promise(resolve => {
          onExit = resolve
          proc.once('close', onExit)
        })
        await backend('desktop.close', { forUpdate: true })
        if (await exited !== 0) throw new Error('桌面服务未正常退出。')
        updates.installAfterClose()
        return
      }
      await backend('desktop.close')
    } catch (error) {
      if (forUpdate) {
        proc.removeListener('close', onExit)
        shutdown = closing = false
        updates.cancelRestart('安装包已下载。待当前任务完成后可重试。')
        if (proc.exitCode !== null || proc.signalCode !== null) {
          try { startBackend() } catch (restartError) {
            dialog.showErrorBox('桌面服务未能恢复', restartError.message)
          }
        }
        dialog.showErrorBox('暂不能安装更新', error.message)
        return
      }
      if (child.exitCode === null && child.stdin.writable) {
        dialog.showErrorBox('关闭未完成', error.message)
        shutdown = closing = false
        return
      }
    }
    window.destroy()
    app.quit()
    return
  }
  if (action === 'desktop.cancelClose') {
    closing = false
    updates.cancelRestart(payload.error ? String(payload.error) : undefined)
    return
  }
  if (!/^(messages|status|settings|reader|usage)\.[a-zA-Z][\w.-]*$/.test(action)
      && !['desktop.bootstrap', 'desktop.openPreferences'].includes(action)) {
    throw new Error('未知的桌面操作。')
  }
  if (Object.hasOwn(fileActions, action)) {
    const key = fileActions[action]
    if (!payload.path || picked.get(key) !== payload.path) throw new Error('请通过文件对话框选择文件。')
    picked.delete(key)
  }
  const result = await backend(action, payload)
  if (installed && action === 'desktop.bootstrap') {
    result.version = app.getVersion()
    // 用户从手动安装的完成页打开时可配置基础设置，自动更新重启照常进入工作台。
    result.setupPending = !installerRestart && (openSetup || profile.setupPending())
  }
  if (action === 'settings.icon' && result.iconPath) window.setIcon(result.iconPath)
  return result
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!window) return
    if (window.isMinimized()) window.restore()
    window.focus()
  })
  app.whenReady().then(async () => {
    // 报告子帧用独立来源，仅按数据库标识取稿；归档 HTML 不获得应用脚本、IPC 或文件权限。
    protocol.handle('msgx', async request => {
      const url = new URL(request.url)
      if (url.hostname === 'report' && request.method === 'GET') {
        const match = /^\/(period|topic)\/id-([^/]+)$/.exec(url.pathname)
        if (!match) return new Response('', { status: 404 })
        try {
          const key = decodeURIComponent(match[2])
          const period = match[1] === 'period'
          if (period && !/^[1-9]\d*$/.test(key)) return new Response('', { status: 404 })
          const html = await backend(period ? 'reader.periodHtml' : 'reader.topicHtml', period ? { id: key } : { key })
          return new Response(html, { headers: {
            'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors msgx://app"
          } })
        } catch {
          return new Response('报告读取失败，请刷新或切换到文字批注。', { status: 404, headers: {'Content-Type':'text/plain; charset=utf-8'} })
        }
      }
      const file = url.pathname.slice(1)
      if (url.hostname !== 'app' || !/^[a-z][\w-]*\.(html|js|css)$/.test(file)) {
        return new Response('', { status: 404 })
      }
      return net.fetch(pathToFileURL(path.join(resources, file)).href)
    })
    session.defaultSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
    Menu.setApplicationMenu(null)
    app.setAppUserModelId(msgxLocalUpdateTest ? 'msgx.desktop.update-test' : 'msgx.desktop')
    startBackend()
    const state = await backend('desktop.bootstrap')
    profile?.saveSelection()
    nativeTheme.themeSource = state.theme === 'light' ? 'light' : 'dark'
    window = new BrowserWindow({
      title: app.getName(), width: 1350, height: 860, minWidth: 820, minHeight: 590,
      icon: state.iconPath || path.join(programRoot, 'assets', 'app-icon.ico'),
      backgroundColor: state.theme === 'light' ? '#fafafa' : '#1b1b1b',
      titleBarStyle: 'hidden', titleBarOverlay: titleBar(state.theme), show: false,
      webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true,
        sandbox: true, nodeIntegration: false }
    })
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    window.webContents.on('will-navigate', event => event.preventDefault())
    window.webContents.on('will-frame-navigate', event => {
      if (event.isMainFrame || event.url.startsWith('msgx://report/')) return
      event.preventDefault()
      void openReportLink(event, entry, url => shell.openExternal(url)).catch(error => {
        if (!window.isDestroyed()) dialog.showErrorBox('无法打开报告链接', error.message)
      })
    })
    const updater = installed && !msgxLocalPreview && process.platform === 'win32'
      ? require('electron-updater').autoUpdater : null
    if (updater) {
      const { configureSignedFeed } = require(path.join(installerRoot, 'signed-feed.cjs'))
      const fs = require('node:fs')
      const keyPath = path.join(programRoot, 'update-public.pem')
      configureSignedFeed(updater, require('electron-updater/out/providers/Provider'),
        () => fs.readFileSync(keyPath, 'utf8'), msgxLocalUpdateTest && msgxTestFeed)
    }
    updates = createUpdates(updater, {
      notify: state => {
        if (!window.isDestroyed()) window.webContents.send('msgx:update', state)
      },
      requestClose: () => {
        if (window.isDestroyed() || closing || shutdown || child.exitCode !== null ||
            child.signalCode !== null || !child.stdin.writable) return false
        window.close()
        return true
      },
      restoreBackend: () => {
        shutdown = closing = false
        try { startBackend() } catch (error) {
          dialog.showErrorBox('桌面服务未能恢复', error.message)
        }
      },
    })
    ipcMain.handle('msgx:call', desktopCall)
    window.on('close', event => {
      if (shutdown) return
      // 桥接进程已退出时，直接关闭窗口。否则渲染层无法完成保存握手。
      if (child.exitCode !== null || !child.stdin.writable) return
      event.preventDefault()
      if (closing) return
      closing = true
      armCloseTimeout()
      window.webContents.send('msgx:close', { attempt: ++closeAttempt, forUpdate: updates.status().phase === 'restarting' })
    })
    window.once('ready-to-show', () => window.show())
    await window.loadURL(entry)
    if (updater) {
      const initial = setTimeout(() => void updates.check(), 10000)
      const periodic = setInterval(() => void updates.check(), 6 * 60 * 60 * 1000)
      window.once('closed', () => {
        clearTimeout(initial)
        clearInterval(periodic)
      })
    }
  }).catch(error => {
    child?.stdin.end()
    dialog.showErrorBox('消息萃取启动失败', error.message)
    app.exit(1)
  })
  app.on('window-all-closed', () => app.quit())
}
