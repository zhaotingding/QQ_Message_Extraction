// 真实窗口验证消息读取/定位；群发交互使用内存替身，不向服务提交。
const assert = require('node:assert/strict');

module.exports = async function checkMessages(evaluate, capture, http) {
  const wait = async (condition, label) => {
    for (let i = 0; i < 80; i++) {
      if (await evaluate(condition)) return;
      await new Promise(resolve => setTimeout(resolve, 125));
    }
    throw new Error(label);
  };
  const click = (label, scope = '#page-messages') => evaluate(`[...document.querySelectorAll(${JSON.stringify(scope + ' button')})].find(b => b.textContent === ${JSON.stringify(label)}).click(); true`);
  await evaluate(`document.querySelector('[data-page="status"]').click(); true`);
  await wait(`document.querySelector('.msgx-current')?.textContent.includes('Electron 实时验收入库')`, '接收消息未显示');
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.msgx-current th')].map(th=>th.textContent)`),
    ['时间', '群', '发送者', '内容', '图片与识别']);
  for (const kind of ['group', 'sender']) {
    const target = `document.querySelector('.msgx-current tbody [data-identity="${kind}"]')`;
    const id = await evaluate(`${target}.dataset.id`);
    await evaluate(`${target}.click(); true`);
    assert.equal(await evaluate(`${target}.getAttribute('aria-pressed')`), 'true');
    await evaluate(`${target}.click(); true`);
    const condition = kind === 'group'
      ? `[...document.querySelectorAll('#page-status select')].some(s=>s.value===${JSON.stringify(id)})`
      : `!document.querySelector('#page-status .filter-chip').hidden`;
    await wait(condition, '二次点击未应用筛选');
  }
  await wait(`[...document.querySelectorAll('.msgx-current tbody tr')].every(r=>r.querySelector('[data-identity=group]')?.dataset.id==='90001' && r.querySelector('[data-identity=sender]')?.dataset.id==='100002')`, '同名发送者或其它群混入组合筛选');
  if (capture) await capture('message-filters.png');
  await click('清除筛选', '#page-status');
  await wait(`document.querySelectorAll('.msgx-current tbody [data-identity=group][data-id="90002"]').length >= 1`, '清除筛选未恢复跨群记录');
  const visibleRows = await evaluate(`(() => {
    const wrap=document.querySelector('.home-feed .msgx-current');
    const header=wrap.querySelector('thead').getBoundingClientRect();
    return [...wrap.querySelectorAll('tbody tr')].map(r=>r.getBoundingClientRect())
      .filter(r=>r.top>=header.bottom && r.bottom<=wrap.getBoundingClientRect().bottom).length;
  })()`);
  const density = await evaluate(`[...document.querySelectorAll('.home-feed .msgx-current tbody tr')].map(r=>r.getBoundingClientRect().height)`);
  assert.ok(density.length >= 4 && Math.max(...density) <= 32, '首页消息行过高 ' + density);
  assert.ok(await evaluate(`(() => { const row=[...document.querySelectorAll('.home-feed tbody tr')].find(r=>r.textContent.includes('长文本图片验收')); return !!row && row.cells[4].textContent.includes('未纳入摘要') && getComputedStyle(row.cells[4]).whiteSpace==='nowrap' && !row.classList.contains('msgx-hit-row'); })()`));
  await evaluate(`[...document.querySelectorAll('.home-feed tbody tr')].find(r=>r.textContent.includes('长文本图片验收')).cells[3].querySelector('button').click()`);
  await wait(`document.querySelector('.home-inspector .msgx-detail-view')?.textContent.includes('全文末尾可见')`, '单行截断后无法查看完整消息');
  if (capture) await capture('home-density.png');
  console.log('首页消息实测行高：' + Math.max(...density) + 'px，完整可见 ' + visibleRows + ' 行');
  assert.ok(visibleRows >= 12, '首页实际可见行数不足');
  await evaluate(`document.querySelector('[data-page="messages"]').click(); true`);
  await wait(`document.querySelector('.msgx-view-activity')?.hidden === false`, '消息页未默认显示群活跃度');
  assert.equal(await evaluate(`[...document.querySelectorAll('.msgx-message-tabs button')].some(b=>b.textContent==='消息列表')`), false);
  // 注入隔离接收服务，经过真实的 9 字下限、入库、只读查询与渲染。
  const baseTime = Math.trunc(Date.now() / 1000) - 180;
  const inject = async events => {
    const response = await fetch('http://127.0.0.1:' + http + '/inject', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(events.map(([id, user, message, group = 90001]) => ({
        post_type: user === 100001 ? 'message_sent' : 'message', message_type: 'group', self_id: 100001,
        group_id: group, user_id: user, message_id: id, time: baseTime + id - 920, message,
        sender: { nickname: user === 100001 ? '我' : '测试群友' },
      }))),
    });
    assert.equal(response.status, 200);
    return (await response.json()).results;
  };
  const initial = await inject([
    [920, 100001, [{type: 'image', data: {}}]],
    [921, 100002, [{type: 'reply', data: {id: 920}}, {type: 'at', data: {qq: '100001'}},
      {type: 'text', data: {text: '这是啥软件'}}]],
    [922, 100001, '自己开发的'],
    [923, 100002, '普通短句'],
    [924, 100003, '[CQ:at,qq=all]请全体成员注意这条公告'],
  ]);
  assert.deepEqual(initial.map(r => r.ok), [true, true, true, false, true]);
  assert.equal(initial[1].filtered, true);
  await click('与我相关');
  const related = `[...document.querySelectorAll('.msgx-view-related tbody tr[data-key]')]`;
  const expectRelated = async (key, messages) => {
    await wait(`document.querySelector('[data-relation="${key}"]')?.getAttribute('aria-pressed') === 'true'
      && JSON.stringify(${related}.map(r => r.cells[4].textContent)) === JSON.stringify(${JSON.stringify(messages)})`,
      '关系筛选或排列有误 ' + key);
  };
  await expectRelated('all', ['自己开发的', '这是啥软件', '[图片]']);
  await click('我发出的');
  await expectRelated('self', ['自己开发的', '[图片]']);
  await click('回复我的');
  await expectRelated('reply', ['这是啥软件']);
  await inject([[925, 100003, '[CQ:reply,id=922]怎么用'], [926, 100002, '[CQ:at,qq=100001]', 90002],
    [927, 100001, '我来说明']]);
  // 不手动点刷新，确保自动读取新消息时保留关系。
  await expectRelated('reply', ['[仅 @]', '怎么用', '这是啥软件']);
  assert.ok(await evaluate(`${related}.every(r => r.cells[2].textContent === '回复我的'
    && getComputedStyle(r.cells[2]).whiteSpace === 'nowrap')`));
  await click('这是啥软件', '.msgx-view-related');
  await wait(`document.querySelector('#inspector-content')?.textContent.includes('这是啥软件')`, '关联消息详情缺失');
  assert.ok(await evaluate(`document.querySelector('.msgx-view-related .msgx-selected-row')?.textContent.includes('这是啥软件')`));
  if (capture) await capture('related-filter.png');
  for (const [kind, id] of [['group', '90001'], ['sender', '100002']]) {
    const cell = `document.querySelector('.msgx-view-related [data-identity="${kind}"][data-id="${id}"]')`;
    await wait(`Boolean(${cell})`, '未找到群或发送者');
    await evaluate(`${cell}.click(); ${cell}.click(); true`);
  }
  await expectRelated('reply', ['这是啥软件']);
  await click('清除筛选');
  await expectRelated('reply', ['[仅 @]', '怎么用', '这是啥软件']);
  await click('全部相关');
  await expectRelated('all', ['我来说明', '[仅 @]', '怎么用', '自己开发的', '这是啥软件', '[图片]']);
  console.log('与我相关的短消息、双重关系去重、收发筛选、群与发送者组合及自动刷新通过');
  await click('关键词消息');
  await click('配置关键词');
  await wait(`document.querySelector('dialog[open] textarea')?.getAttribute('aria-label') === '关键词规则，每行一条'`, '规则窗口未打开');
  await evaluate(`document.querySelector('dialog[open] textarea').value='re:^(?!.*广告).*(?:实时验收入库|重置|)'; true`);
  await click('保存并生效', 'dialog[open]');
  await wait(`[...document.querySelectorAll('.msgx-view-keywords .msgx-hit-row button')].some(b => b.textContent === 'Electron 实时验收入库')`, '关键词筛选未生效');
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.msgx-view-keywords .keyword-label')].map(e=>e.textContent).sort()`), ['实时验收入库', '重置', '重置'].sort());
  const keywordHeights = await evaluate(`[...document.querySelectorAll('.msgx-view-keywords .msgx-hit-row')].map(r=>r.getBoundingClientRect().height)`);
  assert.ok(keywordHeights.length === 3 && keywordHeights.every(h => h === keywordHeights[0] && h <= 32), '长 OCR 与短文本必须等高');
  assert.ok(await evaluate(`[...document.querySelectorAll('.keyword-excerpt')].some(b=>b.title.includes('重置') && b.querySelector('mark'))`));
  if (capture) await capture('keyword-density.png');
  await evaluate(`[...document.querySelectorAll('.msgx-view-keywords .msgx-hit-row button')].find(b => b.textContent === 'Electron 实时验收入库').click(); true`);
  await wait(`[...document.querySelectorAll('#page-messages p')].some(p => p.textContent.includes('同群历史上下文'))`, '关键词未定位到同群历史');
  await click('返回关键词消息');
  await wait(`document.querySelector('.msgx-view-keywords mark')?.textContent === '实时验收入库'`, '未返回到带高亮的关键词');
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.msgx-view-keywords th')].map(th=>th.textContent)`),['时间','内容','命中关键词','群','发送者']);
  await evaluate(`document.querySelector('[data-page="status"]').click(); true`);
  await wait(`[...document.querySelectorAll('.home-feed .msgx-current td:nth-child(4) mark')].some(m => m.textContent === '实时验收入库')`, '首页正文未标绿');
  assert.ok(await evaluate(`[...document.querySelectorAll('.home-feed mark')].every(m=>getComputedStyle(m).color !== getComputedStyle(m.parentElement).color)`));
  const setRange = n => evaluate(`(() => {const i=document.querySelector('.home-feed .msgx-limit');
    i.value=${n}; i.dispatchEvent(new Event('change')); return true;})()`);
  await setRange(301);
  await wait(`document.querySelector('.home-feed [aria-live]')?.textContent.includes('第 1–300 条 · 范围 301 条')`, '首页范围被截断');
  await click('较早一页', '#page-status');
  await wait(`document.querySelector('.home-feed [aria-live]')?.textContent.includes('第 301–301 条')`, '末页超出填写范围');
  assert.equal(await evaluate(`document.querySelectorAll('.home-feed tbody tr').length`), 1);
  await setRange(2000);
  await wait(`document.querySelector('.home-feed [aria-live]')?.textContent.includes('第 1–300 条 · 范围 2000 条')`, '修改范围未回到最新页');
  await click('较早一页', '#page-status');
  const old = `[...document.querySelectorAll('.home-feed td:nth-child(4) button')].find(b=>b.textContent.includes('旧记录重置'))`;
  await wait(`${old}?.querySelector('mark')?.textContent==='重置'`, '规则保存前入库的旧消息未标绿');
  await evaluate(`(() => {const b=${old}; b.scrollIntoView({block:'center'}); b.click(); return true;})()`);
  await wait(`document.querySelectorAll('.home-detail .msgx-detail-body mark').length === 2 &&
    [...document.querySelectorAll('.home-detail pre mark')].filter(m=>m.textContent === '重置').length === 4`,
    '旧消息完整正文、OCR 或语义中的命中未标绿');
  assert.ok(await evaluate(`document.querySelector('.home-detail .msgx-detail-body').textContent.endsWith('末尾再重置。')`));
  assert.ok(await evaluate(`(() => {
    const mark=${old}.querySelector('mark'), box=mark.getBoundingClientRect(), grid=mark.closest('.msgx-current');
    const ink=document.createElement('span'); ink.style.color='var(--keyword-ink)'; grid.append(ink);
    const green=getComputedStyle(ink).color; ink.remove();
    return box.top >= grid.querySelector('thead').getBoundingClientRect().bottom && box.bottom <= grid.getBoundingClientRect().bottom &&
      [mark,...document.querySelectorAll('.home-detail pre mark')].every(m=>getComputedStyle(m).color===green);
  })()`), '翻到旧消息时，列表可见范围和详情必须使用关键词绿色');
  if (capture) await capture('home-history-keywords.png');
  await click('较新一页', '#page-status');
  await wait(`document.querySelector('.home-feed [aria-live]')?.textContent.includes('实时消息 · 第 1–300 条')`, '未恢复实时页');
  await setRange(200);
  await evaluate(`document.querySelector('[data-page="messages"]').click(); true`);

  const result = await evaluate(`(async () => {
    const { mount } = await import('msgx://app/messages.js');
    const host = document.createElement('section');
    document.querySelector('#pages').prepend(host);
    const submitted = [];
    const fake = {
      state: {}, notify() {},
      async call(action, payload) {
        if (action === 'messages.recent') return { live:false, items:[], related:[], related_account:'888', activity:{} };
        if (action === 'messages.group-status') return { result:null, offline:true };
        if (action === 'messages.group-preview') return { remembered:[], result:{
          token:'example-token', account:'888', excluded:[], text:payload.text, interval_seconds:payload.interval_seconds,
          groups:[{group_id:'90001', group_name:'甲群'}, {group_id:'90002', group_name:'乙群'}]
        } };
        if (action === 'messages.group-confirm') { submitted.push(payload); return { result:null }; }
        throw new Error('unexpected synthetic action: ' + action);
      }
    };
    const clean = mount(host, fake);
    const settle = () => new Promise(resolve => setTimeout(resolve, 0));
    const button = (prefix, within = host) => [...within.querySelectorAll('button')].find(b => b.textContent.startsWith(prefix));
    const change = input => input.dispatchEvent(new Event('change', { bubbles:true }));
    try {
      await settle();
      button('群发喊话').click();
      await settle();
      host.querySelector('textarea').value = '<img src=x onerror=evil> 核对正文';
      button('预览群发范围').click();
      await settle();
      const preview = host.querySelector('dialog[open]');
      const groups = [...preview.querySelectorAll('fieldset input')];
      const ack = preview.querySelector('input:not(fieldset input)');
      const submit = button('确认发送', preview);
      const initial = submit.disabled && groups.every(input => !input.checked)
        && preview.textContent.includes('QQ 888') && preview.textContent.includes('甲群（90001）')
        && preview.textContent.includes('乙群（90002）')
        && preview.textContent.includes('间隔 30 秒')
        && preview.querySelector('pre').textContent === '<img src=x onerror=evil> 核对正文'
        && !preview.querySelector('img');
      ack.checked = true;
      change(ack);
      const emptyRejected = submit.disabled;
      groups[1].checked = true;
      change(groups[1]);
      const selectionRequiresAck = !ack.checked && submit.disabled;
      ack.checked = true;
      change(ack);
      submit.click();
      await settle();
      button('预览群发范围').click();
      await settle();
      button('取消', host.querySelector('dialog[open]')).click();
      await settle();
      return { initial, emptyRejected, selectionRequiresAck, submitted };
    } finally {
      clean();
      host.remove();
    }
  })()`);
  assert.equal(result.initial, true, '预览未如实展示账号、正文或候选群，或初始群被预选');
  assert.equal(result.emptyRejected, true, '空选仍可以发送');
  assert.equal(result.selectionRequiresAck, true, '修改勾选后没有重新要求核对');
  assert.deepEqual(result.submitted, [{ token: 'example-token', confirmed: true, groups: ['90002'] }]);
  return '本地消息、关键词保存及同群定位通过。模拟群发验证了空选拦截、勾选后重新确认、精确群号和取消。';
};
