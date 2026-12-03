// 在已导入隔离夹具的 Electron 窗口中走通读取、批注、切换保存与用量来源。
const assert = require('node:assert/strict')

module.exports = async function checkReaderAndUsage(evaluate, capture, frameValue, typeText) {
  const wait = async (condition, label) => {
    for (let i = 0; i < 80; i++) {
      if (await evaluate(condition)) return
      await new Promise(resolve => setTimeout(resolve, 125))
    }
    throw new Error(label)
  }
  const go = page => evaluate(`document.querySelector('[data-page="${page}"]').click(); true`)
  const clickLabel = label => evaluate(`[...document.querySelectorAll('#page-reader button')].find(b=>b.textContent===${JSON.stringify(label)}).click(); true`)
  const waitFrame = async (kind, expression) => {
    for(let i=0;i<80;i++){
      if(await frameValue(kind,expression)) return
      await new Promise(resolve=>setTimeout(resolve,125))
    }
    throw Error(kind+' 报告子帧未呈现目标内容')
  }
  // 在真实阅读子帧中检查桌面宽度，验收后还原窗口内的实际栏宽。
  const checkWideReport = async expression => {
    const frame = "document.querySelector('iframe[title=\"周期报告图文版\"]')"
    const previous = await evaluate(frame + ".style.width")
    try {
      await evaluate(frame + ".style.width='1240px'; true")
      await waitFrame('period', "window.innerWidth >= 1200 && (" + expression + ")")
    } finally {
      await evaluate(frame + ".style.width=" + JSON.stringify(previous) + "; true")
    }
  }
  await go('reader')
  await wait(`!!document.querySelector('iframe[title="周期报告图文版"][src]')`, '默认图文阅读未加载')
  await waitFrame('period', "document.title==='桌面验收摘要' && document.querySelectorAll('table tr').length===3 && document.querySelectorAll('.bar-track').length===2 && !!document.querySelector('figure.diagram') && !window.msgx")
  await waitFrame('period', "document.querySelector('.report-illustration img')?.naturalWidth > 400 && document.querySelector('.report-illustration figcaption').textContent.includes('技术示意图') && document.querySelectorAll('section.story').length===2")
  await checkWideReport(`(() => {
    const story = document.querySelector('#story-1'), table = story.querySelector('.comparison');
    const note = table.closest('.evidence-pair').querySelector('p').getBoundingClientRect();
    const bounds = table.getBoundingClientRect();
    return bounds.width >= story.clientWidth - 2 && bounds.top >= note.bottom - 1;
  })()`)
  await waitFrame('period', "document.querySelector('nav.map').getBoundingClientRect().bottom <= document.querySelector('#story-1').getBoundingClientRect().top + 1 && document.querySelectorAll('.contents-story').length===2 && !!document.querySelector('.story-lead') && !document.querySelector('.meta')")
  await frameValue('period', "document.querySelector('a[href=\"#daily-briefs\"]').click(); true")
  await waitFrame('period', "location.hash==='#daily-briefs' && document.querySelector('#daily-briefs').textContent.includes('可保存本地表格')")
  await frameValue('period', "document.querySelector('.evidence-links a').click(); true")
  await waitFrame('period', "location.hash.startsWith('#evidence-')")
  assert.ok(await evaluate(`document.querySelector('iframe[title="周期报告图文版"]').getAttribute('sandbox')===''`))
  assert.ok(await evaluate(`document.querySelector('iframe[title="周期报告图文版"]').contentDocument===null`))
  await frameValue('period', "window.scrollTo({top:0,behavior:'instant'}); true")
  await capture?.('reader-visual-edition.png')
  await clickLabel('批注与朗读')
  await wait(`document.querySelector('.reader-article')?.textContent.includes('桌面验收摘要')`, '摘要未呈现')
  assert.equal(await evaluate(`document.querySelector('.reader-mark-blue')?.textContent`), '原有批注')
  assert.equal(await evaluate(`document.querySelector('select[aria-label="阅读状态"]').value`), 'skimmed')
  assert.equal(await evaluate(`document.querySelectorAll('.reader-outline button').length`), 2)
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.reader-filters input:checked')].map(b => b.value)`),
    ['daily', 'weekly', 'monthly'])
  await capture?.('reader-colors.png')
  const palette = await evaluate(`[...document.querySelectorAll('.reader-entry')].map(b => {
    const rgb = getComputedStyle(b).backgroundColor.match(/\\d+/g).map(Number);
    return [b.dataset.readState, rgb];
  })`)
  assert.deepEqual(palette.map(([state]) => state), ['skimmed', 'deep', 'unread'])
  assert.ok(palette[0][1][2] > palette[0][1][1], '粗读卡片未呈现蓝色背景')
  assert.ok(palette[1][1][1] > palette[1][1][2], '精读卡片未呈现绿色背景')

  // Unicode 选区跨业务边界确认保存时没有被前面的 emoji 错位。
  await evaluate(`(() => {
    const mark = document.querySelector('.reader-mark-blue');
    const range = document.createRange();
    range.selectNodeContents(mark);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    [...document.querySelectorAll('#page-reader button')].find(b => b.textContent === '红色重点').click();
    return true;
  })()`)
  await wait(`document.querySelector('.reader-mark-red')?.textContent === '原有批注'`, '批注未写入')
  await evaluate(`(() => {
    const field = document.querySelector('textarea[aria-label="我的心得"]');
    field.value = 'Electron 验收心得 🧪';
    return true;
  })()`)
  await go('usage')
  await wait(`document.querySelector('.usage-page')?.textContent.includes('$0.000100')`, '用量明细未呈现')
  assert.equal(await evaluate(`document.querySelectorAll('.usage-chart svg').length`), 1)
  assert.ok(await evaluate(`!document.querySelector('.usage-page').textContent.includes('次未知') && document.querySelector('.spend-cards').textContent.includes('¥0.040000')`))
  await capture?.('native-spending.png')
  await evaluate(`(() => { const unit=document.querySelector('select[aria-label="图表币种"]');unit.value='cny';unit.dispatchEvent(new Event('change')); })()`)
  assert.equal(await evaluate(`document.querySelectorAll('.usage-chart rect title').length`), 1)
  assert.ok(await evaluate(`document.querySelector('.usage-chart rect title').textContent.includes('人民币供应商 / 验收图像 ¥0.040000')`))
  // 按关联消息选中对应的已知账目。
  await evaluate(`[...document.querySelectorAll('.usage-source')].find(b => b.textContent.includes('消息 #')).click(); true`)
  await wait(`document.querySelector('.usage-sources')?.textContent.includes('关联消息验收文本')`, '账目关联消息未呈现')
  assert.ok(await evaluate(`(() => {
    const detail = [...document.querySelectorAll('.usage-table')].at(-1);
    const b = [...detail.querySelectorAll('th button')].find(b => b.textContent === '美元 USD');
    b.click();
    return detail.tBodies[0].rows[0].cells[7].textContent === '$0.000100' &&
           [...detail.tBodies[0].rows].at(-1).cells[7].textContent === '—';
  })()`), '金额排序未区分未知费用')
  await go('reader')
  await wait(`document.querySelector('textarea[aria-label="我的心得"]')?.value === 'Electron 验收心得 🧪'`, '切换后心得未恢复')
  assert.equal(await evaluate(`document.querySelector('.reader-mark-red')?.textContent`), '原有批注')
  await evaluate(`document.querySelector('.reader-filters input[value="daily"]').click(); true`)
  await wait(`document.querySelector('.reader-article')?.textContent.includes('周报验收')
    && !document.querySelector('.reader-filters input').disabled`, '周报月报多选未生效')
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.reader-entry strong')].map(b => b.textContent)`), ['周报验收', '月报验收'])
  assert.deepEqual(await evaluate(`window.msgx.call('reader.filters')`), ['weekly', 'monthly'])
  await go('status')
  await wait(`!document.querySelector('#page-reader')`, '阅读页未退出')
  await go('reader')
  await wait(`!document.querySelector('.reader-filters input').disabled
    && document.querySelectorAll('.reader-entry').length === 2`, '重新打开阅读页未恢复已保存筛选')
  await clickLabel('图文阅读')
  await waitFrame('period', "document.title==='周报验收' && !!document.querySelector('h2') && !document.querySelector('script')")
  await waitFrame('period', "document.querySelector('.report-photo img')?.naturalWidth===128")
  await checkWideReport(`(() => {
    const story = document.querySelector('#story-1'), parent = story.closest('.stories');
    const right = story.getBoundingClientRect().left + parent.clientWidth / 2;
    const range = document.createRange();
    range.selectNodeContents(story.querySelector('p:last-child'));
    return story.clientWidth >= parent.clientWidth - 2 && [...range.getClientRects()].some(r => r.left >= right);
  })()`)
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.reader-filters input:checked')].map(b => b.value)`), ['weekly', 'monthly'])
  const reportTab = label => evaluate(`[...document.querySelectorAll('.reader-tabs button')].find(b=>b.textContent===${JSON.stringify(label)}).click(); true`)
  await reportTab('主题报')
  await wait(`!!document.querySelector('.topic-options [data-name="RAG"]') && !!document.querySelector('.topic-article iframe[src]')`, '主题候选或图文阅读未显示')
  await waitFrame('topic', "document.querySelector('p .revision-new')?.textContent==='追加召回结果。' && document.querySelector('p .revision-new').previousSibling.textContent==='旧信息。' && !!document.querySelector('figure.diagram') && !window.msgx")
  await waitFrame('topic', "document.querySelector('.updated-visual .report-illustration img')?.naturalWidth>400 && document.querySelector('.edition-contents .evidence-links').textContent.includes('从文档到复验')")
  await capture?.('topic-report.png')
  await clickLabel('增量更新')
  await wait("document.querySelector('.action-confirm[open]')?.textContent.includes('新增或已修订')", '增量更新未说明所用材料')
  await evaluate("document.querySelector('.action-confirm[open] .confirm-no').click(); true")
  await wait("!document.querySelector('.action-confirm[open]')", '取消增量更新后对话框未关闭')
  await waitFrame('topic', "document.querySelector('p .revision-new')?.textContent==='追加召回结果。'")
  await clickLabel('新建主题')
  await evaluate(`document.querySelector('input[aria-label="主题名称"]').focus(); true`)
  await typeText('手动隔离专题')
  await evaluate(`document.querySelector('textarea[aria-label="匹配关键词"]').focus(); true`)
  await typeText('不存在的验收词甲、隔离术语乙')
  await clickLabel('保存匹配词')
  await wait(`document.querySelector('.topic-side [role=status]').textContent.includes('匹配词已保存')`, '手输匹配词未保存')
  assert.deepEqual(await evaluate(`window.msgx.call('reader.topics',{}).then(r=>r.reports.find(t=>t.name==='手动隔离专题').keywords)`),['不存在的验收词甲','隔离术语乙'])
  await clickLabel('生成主题报')
  await wait(`!!document.querySelector('.action-confirm[open]')`, '手动生成未要求确认')
  await evaluate(`document.querySelector('.action-confirm .confirm-yes').click(); true`)
  await wait(`document.querySelector('.topic-side [role=status]').textContent.includes('没有匹配')`, '空资料应无模型请求并明确反馈')
  await reportTab('日报 · 周报 · 月报')
  await wait(`document.querySelector('.reader-layout')?.hidden === false`, '无法返回周期报告')
  return '真实报告子帧、表格数值条与导图跳转、手输多关键词保存与生成入口、主题增量高亮、Unicode 批注和阅读历史通过'
}
