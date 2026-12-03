// 报告的脚本被 CSP 禁用。只把用户刚在该子帧点中的网页链接交给系统浏览器。
async function openReportLink(event, entry, openExternal) {
  const frame = event.initiator
  if (!frame || frame !== event.frame || frame.parent?.url !== entry
      || !frame.url.startsWith('msgx://report/') || !/^https?:\/\//i.test(event.url)) return
  const href = await frame.executeJavaScript(
    "navigator.userActivation.isActive && document.activeElement?.closest('a[href]')?.href")
  if (href === event.url) await openExternal(href)
}

module.exports = { openReportLink }
