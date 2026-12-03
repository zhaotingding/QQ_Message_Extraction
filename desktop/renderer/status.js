import { el, button } from './controls.js'
import { glyph, decorateAction } from './workbench.js'
import { mount as mountMessages } from './messages.js'

const dateFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short' })
const date = value => value ? dateFormat.format(new Date(value * 1000)) : '—'
const yuan = value => value == null ? '—' : '¥' + Number(value).toFixed(2)
function displaySpend(totals, prefix) {
  if (!totals) return '—'
  return ['usd', 'cny'].map(unit => {
    const amount = totals[prefix + unit].toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 4})
    return el('span', {className: 'spend-line'}, el('small', {}, unit.toUpperCase()), amount)
  })
}
const summaries = { daily: '日报', weekly: '周报', monthly: '月报' }

export function mount(container, app) {
  let live = true
  let loading = false
  let busy = false
  let pendingAction = ''
  let statusEpoch = 0
  let qrMtime
  let status
  let billing
  let spending, nextSpending = 0
  let shownReports
  const note = el('p', { className: 'muted', role: 'status' })
  const qr = el('dialog', { className: 'qr-dialog' })
  const qrHint = el('p', { className: 'muted' })
  const qrImage = el('img', { alt: '目标 QQ 登录二维码', width: 220, height: 220 })
  qr.append(el('h2', {}, '扫描登录二维码'), qrImage, qrHint, button('关闭', () => qr.close()))
  const metrics = el('div', { className: 'metrics' })
  const mode = el('p', { className: 'muted' })
  const reports = el('ul', { className: 'status-summary-list' })
  const schedule = el('p', { className: 'muted', role: 'status' })
  const switchLabel = el('span', { id: 'service-power-action', className: 'service-power-label' }, '启动服务')
  const serviceSwitch = el('button', { type: 'button', className: 'service-switch', role: 'switch',
    'aria-label': '接收服务电源', 'aria-describedby': 'service-power-action',
    onclick: () => operate(status?.serviceRunning || status?.recovering ? 'status.stop' : 'status.start') }, glyph('power'))
  const powerControl = el('div', { className: 'service-power-control' }, serviceSwitch, switchLabel)
  const restart = button('强制重启协议端', async () => {
    if (!status?.account && !status?.managedProtocol) return app.notify('请先保存目标 QQ 号。')
    const account = status.account
    const message = status.managedProtocol ? '重启本应用的内置协议端，重新显示登录二维码。'
      : '重启目标 QQ ' + account + ' 的 NapCat，会先检查接收服务，随后可能需要 UAC 授权。'
    if (await app.confirm('强制重启协议端', message)) {
      await operate('status.restart', { account })
    }
  })
  restart.classList.add('service-restart')
  restart.prepend(glyph('rocket'))
  const bill = button('刷新账单', () => operate('status.billing'))
  container.classList.add('status-page')
  const messages = el('section', { className: 'home-feed', 'aria-label': '最近消息' })
  const folder = button('打开数据目录', () => operate('status.openData'))
  const platform = button('官方平台', () => operate('status.openBilling'))
  decorateAction(bill, 'refresh'); decorateAction(folder, 'folder'); decorateAction(platform, 'external')
  const openLogs = decorateAction(button('运行日志', () => app.navigate('logs')), 'logs')
  container.append(el('div', { className: 'status-commandbar' },
    el('div', { className: 'toolbar', role: 'group', 'aria-label': '接收服务' }, powerControl, restart), openLogs), messages, qr)
  const detail = el('section', { className: 'home-detail', hidden: true })
  app.setInspector(el('div', { className: 'home-inspector' },
    el('section', { className: 'status-overview' }, note, metrics, mode,
      el('div', { className: 'toolbar' }, bill, platform, folder)), detail,
    el('section', { className: 'status-summary', 'aria-label': '自动摘要' }, el('h3', {}, '自动摘要'), schedule, reports)), '接收概览')
  const cleanupMessages = mountMessages(messages, { ...app, setInspector: content => detail.replaceChildren(...(content ? [content] : [])) },
    { listOnly: true, onSelect: () => { detail.hidden = false; app.showInspector() } })

  function enable() {
    const running = Boolean(status?.serviceRunning || status?.recovering)
    serviceSwitch.setAttribute('aria-checked', String(running))
    serviceSwitch.disabled = busy || !status || status.starting || status.stopping || (!running && status.protocolSkipped)
    switchLabel.textContent = pendingAction === 'status.stop' || status?.stopping ? '正在停止…'
      : pendingAction === 'status.start' || status?.starting ? '正在启动…' : running ? '停止服务' : '启动服务'
    serviceSwitch.title = switchLabel.textContent
    restart.disabled = busy || !status || status.stopping || status.protocolSkipped || (!status.account && !status.managedProtocol)
    bill.disabled = busy || !status?.health?.ok
  }

  async function operate(action, payload) {
    if (busy) return
    busy = true
    pendingAction = action
    statusEpoch++
    enable()
    try {
      const result = await app.call(action, payload)
      if (action === 'status.start' || action === 'status.stop') {
        statusEpoch++
        status = null
      }
      if (action === 'status.billing') { billing = result; nextSpending = 0 }
      if (result.note || result.message) app.notify(result.note || result.message)
      await refresh()
    } catch (error) {
      app.notify(error.message)
    } finally {
      busy = false
      pendingAction = ''
      enable()
    }
  }

  function recoveryControls(job, label) {
    const period = job.start_date + ' — ' + job.end_date
    if (job.recovery_action === 'missing' || job.recovery_action === 'terminal') {
      const missing = job.recovery_action === 'missing'
      const reason = missing ? '服务端找不到原响应（404）' : job.error
      return [el('small', {'data-tone':'failure'}, reason + '。重新生成可能再次计费。'),
        missing ? button('查询原结果', () => operate('status.retrySummary', {...job, retrieve_only: true})) : null,
        button('重新生成' + label, async () => {
          if (await app.confirm('重新生成' + label, period + '：' + reason + '。将使用原任务保存的材料和模型档案发起新请求，本次可能再次计费。')) {
            await operate('status.regenerateSummary', {...job, confirmed: true})
          }
        })]
    }
    if (job.recovery_action === 'retrieve') {
      const query = button('查询原结果', () => operate('status.retrySummary', {...job, retrieve_only: true}))
      const legacy = /^HTTP 404\b/.test(job.error || '')
      return [legacy ? el('small', {}, '旧记录提示 HTTP 404，请先查询原结果。') : null, query]
    }
    return button('确认补生成', async () => {
      if (await app.confirm('补生成摘要', '补生成 ' + period + ' 的摘要。原请求可能已计费，重新生成可能重复收费。')) {
        await operate('status.retrySummary', job)
      }
    })
  }

  function renderReports(health) {
    const task = health.summary_schedule || {}
    const { failures = [], next_runs: nextRuns = {} } = task
    const latest = health.latest_reports || {}
    const signature = JSON.stringify([health.ok, task.state, task.kind, task.start_date, task.end_date,
      task.awaiting_response, latest, nextRuns, failures])
    if (shownReports === signature) return
    shownReports = signature
    // 右栏顶部只显示调度进度，任务错误和补生成归到对应报告。
    const pending = { pending: task.awaiting_response ? '等待查询原结果' : '等待调度', waiting: '等待前置摘要', settling: '正在等待消息入库',
      running: task.awaiting_response ? '后台请求已受理' : '正在生成' }
    schedule.textContent = health.ok ? pending[task.state] || '' : '服务停止时暂停调度。'
    schedule.dataset.tone = pending[task.state] && health.ok ? 'pending' : ''
    reports.replaceChildren(...Object.entries(summaries).map(([kind, label]) => {
      const item = latest[kind]
      const next = nextRuns[kind]
      const blocked = failures.filter(job => job.kind === kind && job.state === 'blocked')
        .sort((a, b) => b.end_date.localeCompare(a.end_date))
      const queued = failures.filter(job => job.kind === kind && job.state === 'pending' && job.recovery_action !== 'retrieve')
        .sort((a, b) => a.start_date.localeCompare(b.start_date))
      const byReason = Map.groupBy(queued, job => job.error || '已入队，等待接收服务处理')
      const latestFailure = blocked.find(job => !item || job.end_date > item.end_date)
      const failureTitle = (job) => ['生成失败', job.start_date + ' — ' + job.end_date, job.error].filter(Boolean).join(' · ')
      const marker = job => el('span', { className: 'summary-failure-light', role: 'img',
        title: failureTitle(job), 'aria-label': failureTitle(job) })
      const retries = failures.filter(job => job.kind === kind && job.state === 'retry')
      const checking = failures.filter(job => job.kind === kind && job.recovery_action === 'retrieve' &&
        (job.state === 'pending' || job.state === 'retry'))
      let progress = ''
      if (task.state === 'running' && task.kind === kind) {
        progress = task.awaiting_response ? task.start_date + ' — ' + task.end_date + ' · 正在查询原响应' : '正在生成'
      } else if (retries.some(job => job.recovery_action !== 'retrieve')) {
        progress = '等待自动重试'
      }
      return el('li', {},
        el('div', { className: 'status-summary-heading' },
          el('strong', {}, label, latestFailure && marker(latestFailure)),
          item && el('small', {}, item.chars + ' 字')),
        el('span', { className: 'status-summary-period' }, item ? [
          el('time', {}, date(item.window_start)), ' — ', el('time', {}, date(item.window_end)),
        ] : '暂无完成记录'),
        progress && el('small', { 'data-tone': 'pending' }, progress),
        next && el('small', {}, '下次 ' + dateFormat.format(new Date(next))),
        checking.map(job => el('div', { className: 'summary-poll' },
          el('small', { 'data-tone': 'pending' }, job.start_date + ' — ' + job.end_date + ' · 已受理，等待取回'),
          job.error ? el('small', {}, job.error) : null,
          job.next_attempt_at > 0 ? el('small', {}, '预计下次查询 ' + date(job.next_attempt_at)) : null)),
        Array.from(byReason, ([reason, jobs]) => el('div', { className: 'summary-queue' },
          el('small', { 'data-tone': 'pending' }, `等待生成 · ${jobs.length} 份`),
          jobs.map(job => el('small', { className: 'status-summary-period' }, job.start_date + ' — ' + job.end_date)),
          el('small', {}, reason))),
        blocked.map(job => el('div', { className: 'summary-retry', title: failureTitle(job) },
          el('small', { 'data-tone': 'failure' }, job === latestFailure ? null : marker(job),
            job.start_date + ' — ' + job.end_date),
          /HTTP 401\b|code=invalid_api_key\b/.test(job.error || '') ?
            el('small', { 'data-tone': 'failure' }, '密钥认证失败，请在「设置 → 模型与 API 密钥」核对摘要档案') : null,
          recoveryControls(job, label))))
    }))
  }

  async function refresh() {
    if (document.hidden || !live || loading) return
    loading = true
    const epoch = statusEpoch
    try {
      const readSpending = Date.now() >= nextSpending;
      const [state, latestSpend] = await Promise.all([app.call('status.read', { qrMtime }),
        readSpending ? app.call('usage.totals') : spending])
      if (readSpending) { spending = latestSpend; nextSpending = Date.now() + 30000 }
      if (!live || epoch !== statusEpoch) return
      status = state
      const h = state.health
      const b = h.billing?.ts >= (billing?.ts || 0) ? h.billing : billing || h.billing || {}
      const protocol = h.protocol || {}
      const connection = app.updateServiceStatus(state)
      const accountHint = state.protocolSkipped ? '未安装 QQ 接收组件，可在安装向导补装' : state.managedProtocol ? '扫码后自动识别 QQ' : '请在设置中保存目标 QQ 号'
      const protocolHint = state.managedProtocol && !h.ws_connected_at ? '' : protocol.message || protocol.detail
      note.textContent = [connection, state.account && !state.protocolSkipped ? '目标 QQ ' + state.account : accountHint,
        protocolHint, h.ok ? '' : state.note, state.login.note].filter(Boolean).join(' · ')
      const entries = [
        ['入库消息', h.stats?.messages ?? '—'],
        ['当前连接', h.ws_conns ?? '—'],
        ['今日消费', displaySpend(spending, 'today_')],
        ['累计消费', displaySpend(spending, '')],
        ['账户余额', b.balance?.ok ? yuan(b.balance.total) : '—'],
      ]
      metrics.replaceChildren(...entries.map(([label, value, detail]) => el('div', {},
        el('span', { className: 'muted' }, label), el('strong', {}, value), detail && el('small', {}, detail))))
      mode.textContent = [
        h.ok ? [h.api_provider, h.api_model, h.api_account_label, h.api_profile && '[' + h.api_profile + ']',
          h.api_auth_error || (h.llm_available ? '模型密钥已配置' : '模型未配置')].filter(Boolean).join(' · ') : '',
        b.platform_error, h.image_analysis?.message,
      ].filter(Boolean).join(' · ')
      renderReports(h)
      if (state.login.qr) {
        qrImage.src = state.login.qr.data
        qrMtime = state.login.qr.mtime
        if (!qr.open) qr.showModal()
      } else if (!state.login.pending && qr.open) qr.close()
      qrHint.textContent = state.login.note
      enable()
    } catch (error) {
      if (live) {
        app.updateServiceStatus(null, error)
        note.textContent = error.message
      }
    } finally {
      loading = false
    }
  }

  enable()
  void refresh()
  document.addEventListener('visibilitychange', refresh)
  const timer = setInterval(refresh, 2000)
  return () => { live = false; clearInterval(timer); document.removeEventListener('visibilitychange', refresh); cleanupMessages() }
}
