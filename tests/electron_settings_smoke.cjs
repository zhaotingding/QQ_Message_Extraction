// 真窗口到本机设置桥接的验收，调用者必须先指定隔离数据根。
const assert = require('node:assert/strict')

module.exports = async function checkSettings(evaluate, capture) {
  const wait = async (condition, label) => {
    for (let i = 0; i < 80; i++) {
      if (await evaluate(condition)) return
      await new Promise(resolve => setTimeout(resolve, 125))
    }
    const failure = await evaluate(`document.querySelector('#page-settings [role="status"]')?.textContent`)
    throw new Error(`${label}，当前反馈 ${failure}`)
  }
  const click = label => evaluate(`(() => {
    const button = [...document.querySelectorAll('#page-settings button')].find(b => b.textContent === ${JSON.stringify(label)});
    if (!button) return false;
    button.click();
    return true;
  })()`)
  const value = (label, content, change = false) => evaluate(`(() => {
    const input = [...document.querySelectorAll('#page-settings .settings-field')]
      .find(e => e.firstElementChild.textContent === ${JSON.stringify(label)})?.lastElementChild;
    if (!input) return false;
    input.value = ${JSON.stringify(content)};
    if (${change}) input.dispatchEvent(new Event('change'));
    return true;
  })()`)
  await evaluate(`document.querySelector('[data-page="settings"]').click(); true`)
  await wait(`!document.querySelector('#page-settings .settings-actions')?.disabled && document.querySelector('#page-settings [role="status"]')?.textContent.includes('本机偏好已加载')`, '设置未呈现')
  const tab = id => evaluate(`document.querySelector('#page-settings [data-category="${id}"]').click(); true`)
  await tab('reception')
  assert.equal(await evaluate("document.querySelectorAll('#page-settings .settings-section:not([hidden])').length"), 2)
  await tab('models')
  assert.ok(await evaluate("!!document.querySelector('.settings-section:not([hidden]) details summary')"))
  await wait(`document.querySelector('.settings-section:not([hidden])')?.textContent.includes('msgx/api/')`, '凭据目标没有显示')
  assert.ok(await value('账户备注（自己辨认密钥归属）', '隔离账户'))
  await click('保存 API 参数')
  await wait(`window.msgx.call('settings.get').then(s=>s.profiles[s.active].account_label==='隔离账户')`, '账户备注未保存')
  await wait(`document.querySelector('select[aria-label="摘要 API 配置"]')?.selectedOptions[0]?.textContent.includes('隔离账户')`, '摘要档案未显示已保存的账户备注')
  if (capture) await capture('settings-models.png')
  await tab('appearance')
  assert.ok(await value('主题', 'light', true))
  await wait(`document.documentElement.dataset.theme === 'light'`, '浅色主题未设置')
  await tab('connection')
  const storedAccount = await evaluate("window.msgx.call('settings.get').then(s=>s.account)")
  assert.equal(storedAccount, '100001')
  assert.ok(await value('目标 QQ 号', '123456'))
  await tab('reports')
  assert.equal(await evaluate("document.querySelectorAll('#page-settings .settings-section:not([hidden])').length"), 1)
  assert.ok(await value('日报目标字数', '4567'))
  assert.ok(await click('保存设置'))
  await wait(`document.querySelector('#page-settings [role="status"]')?.textContent.startsWith('设置已保存')`, '保存设置失败')
  assert.ok(await value('日报目标字数', '9999'))
  assert.ok(await click('重新加载全部'))
  await wait(`!document.querySelector('#page-settings .settings-actions')?.disabled && [...document.querySelectorAll('#page-settings .settings-field')].find(e => e.firstElementChild.textContent === '日报目标字数')?.lastElementChild.value === '4567'`, '已保存设置未读回')
  await tab('connection')
  assert.equal(await evaluate("window.msgx.call('settings.get').then(s=>s.account)"), storedAccount)
  await tab('images')
  if (capture) await capture('settings-images.png')
  await evaluate(`const input=document.querySelector('.settings-search input'); input.value='密钥'; input.dispatchEvent(new Event('input')); true`)
  assert.equal(await evaluate("document.querySelectorAll('.settings-nav button:not([hidden])').length"), 1)
  await evaluate(`document.querySelector('.settings-search input').value=''; document.querySelector('.settings-search input').dispatchEvent(new Event('input')); true`)
  assert.ok(await click('编辑图片主题与评分规则'))
  await wait(`document.querySelector('dialog.settings-rules')?.open`, '图片规则弹窗未打开')
  assert.ok(await evaluate(`(() => {
    const dialog = document.querySelector('dialog.settings-rules');
    dialog.querySelector('textarea').value = 'GPU 模型训练信息';
    [...dialog.querySelectorAll('button')].find(b => b.textContent === '试匹配').click();
    return true;
  })()`))
  await wait(`document.querySelector('dialog.settings-rules [role="status"]')?.textContent.includes('本地得分')`, '图片规则试匹配失败')
  await evaluate(`[...document.querySelectorAll('dialog.settings-rules button')].find(b => b.textContent === '关闭').click(); true`)
  await tab('appearance')
  assert.ok(await value('主题', 'dark', true))
  await wait(`document.documentElement.dataset.theme === 'dark'`, '深色主题未恢复')
  // 单独挂载设置页，只替换系统选文件与文件读取，档案保存仍经过实际桌面桥接。
  const transfer = await evaluate(`(async () => {
    const {mount} = await import('msgx://app/settings.js');
    const host = document.createElement('div');
    const initial = await window.msgx.call('settings.get');
    const draft = {id:'smoke_import', profile:{...initial.profiles[initial.active],account_label:'导入账户'},
      legacy:false, fingerprint:'',target:'msgx/api/fixture'};
    let keyWrites = 0;
    const dispose = mount(host, {state:{settingsCategory:'models'}, setTheme(){}, notify(){},
      call(action, payload) {
        if (action === 'desktop.pickFile') return 'fixture.yaml';
        if (action === 'settings.api.import') return draft;
        if (action === 'settings.key.save') { keyWrites++; throw Error('草稿不应写入凭据'); }
        return window.msgx.call(action, payload);
      }});
    const idle = async () => {
      for (let i=0; i<160 && host.querySelector('.settings-actions').disabled; i++)
        await new Promise(resolve => setTimeout(resolve, 25));
      if (host.querySelector('.settings-actions').disabled) throw Error('设置页仍在处理操作');
    };
    const press = async caption => {
      [...host.querySelectorAll('button')].find(b => b.textContent === caption).click();
      await idle();
    };
    try {
      await idle();
      await press('导入 YAML');
      const before = (await window.msgx.call('settings.get')).active;
      await press('保存 / 替换密钥');
      await press('保存 API 参数');
      const after = await window.msgx.call('settings.get');
      return [before === initial.active, after.active, after.profiles[after.active].account_label, keyWrites];
    } finally {
      dispose();
      await window.msgx.call('settings.profile.select', {id:initial.active});
    }
  })()`)
  assert.deepEqual(transfer, [true, 'smoke_import', '导入账户', 0])
  // 首次设置选择另一档案并保存后，下一次摘要须使用该档案。这里不接触系统凭据。
  const setupActions = await evaluate(`(async () => {
    const { showFirstRun } = await import('msgx://app/first-run.js');
    const calls = [];
    const profiles = Object.fromEntries(['one','two'].map(id=>[id,{account_label:id,provider:'Fixture',model:'sample',base_url:'https://fixture.invalid'}]));
    const mock = {state:{}, async call(action,p) {
      if(action==='settings.get') return {profiles,active:'one',theme:'dark'};
      if(action==='settings.key.status') return {configured:false};
      calls.push([action,p?.id]); return {active:p?.id};
    }};
    showFirstRun(mock);
    for(let i=0; i<40 && !document.querySelector('#first-run-profile option'); i++) await new Promise(r=>setTimeout(r,10));
    const select=document.querySelector('#first-run-profile');
    select.value='two';select.dispatchEvent(new Event('change'));
    document.querySelector('#first-run-dialog [type=submit]').click();
    for(let i=0; i<40 && document.querySelector('#first-run-dialog'); i++) await new Promise(r=>setTimeout(r,10));
    return calls;
  })()`)
  assert.deepEqual(setupActions, [['settings.profile.select','two'],['desktop.setup.complete',null]])
  return '账户备注与凭据目标、导入草稿归属、首次设置档案选择、主题与 YAML 保存读回、图片规则本地试匹配通过'
}
