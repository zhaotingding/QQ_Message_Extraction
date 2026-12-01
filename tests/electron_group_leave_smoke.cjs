// 仅由隔离 Electron 父套件传入临时回环端口。所有 QQ 行为由本进程模拟。
const assert = require('node:assert/strict')

module.exports = async function checkGroupLeave(evaluate, capture, port, wait) {
  const members = new Map([['90001', '隔离同名群'], ['90002', '隔离同名群']])
  const writes = []
  let role = 'member', hold = true, release
  const peer = new WebSocket('ws://127.0.0.1:' + port + '/onebot/ws', {headers: {'X-Self-ID':'100001'}})
  peer.addEventListener('message', ({data}) => {
    const {action, params, echo} = JSON.parse(data)
    const reply = result => peer.send(JSON.stringify({status:'ok', retcode:0, data:result, echo}))
    if (action === 'get_login_info') reply({user_id:100001})
    else if (action === 'get_group_list') reply([...members].map(([group_id,group_name]) => ({group_id,group_name})))
    else if (action === 'get_group_member_info') {
      if (hold) { hold = false; release = () => reply({role}) }
      else reply({role})
    } else if (action === 'set_group_leave') {
      writes.push(params)
      members.delete(String(params.group_id))
      reply(null)
    } else peer.send(JSON.stringify({status:'failed',retcode:1404,echo}))
  })
  const until = async (expr, why) => {
    try { await wait(() => evaluate(expr), why) }
    catch (error) {
      const feedback = await evaluate("document.querySelector('dialog[open]')?.textContent || [...document.querySelectorAll('.msgx-messages [role=status]')].filter(n=>n.offsetHeight).map(n=>n.textContent).join(' / ')")
      throw Error(why + ' · ' + feedback, {cause:error})
    }
  }
  const click = (selector, label) => evaluate(`[...document.querySelectorAll(${JSON.stringify(selector)})]
    .find(b=>b.textContent===${JSON.stringify(label)} && b.getBoundingClientRect().width>0).click(); true`)
  const options = "window.msgx.call('messages.recent',{view:'list',limit:1}).then(r=>r.groups)"
  const history = () => evaluate("window.msgx.call('messages.recent',{view:'list',group_id:'90002',member_history:true,limit:300}).then(r=>r.items.map(m=>[m.id,m.text,m.images.map(i=>[i.id,i.ocr_text,i.vision_text])]))")
  const notice = (type, gid, user) => peer.send(JSON.stringify({post_type:'notice', notice_type:type,
    sub_type:type==='group_decrease'?'leave':'approve', self_id:100001, group_id:Number(gid), user_id:user, time:Math.floor(Date.now()/1000)}))
  try {
    await new Promise((resolve,reject) => {
      peer.addEventListener('open',resolve,{once:true})
      peer.addEventListener('error',()=>reject(Error('隔离协议端未连接')),{once:true})
    })
    await until(`${options}.then(gs=>gs.filter(g=>g.group_name==='隔离同名群').length===2)`, '成员快照未读取')
    await evaluate("document.querySelector('[data-page=messages]').click(); true")
    const row = "document.querySelector('.msgx-view-activity tr[data-key=\"90002\"]')"
    await until(`${row}?.textContent.includes('隔离同名群')`, '活跃榜未出现同名群')
    const activity = '#page-messages .msgx-view-activity'
    const clickRow = (gid, cell) => evaluate(`document.querySelector('${activity} tr[data-key="${gid}"] ${cell}').click(); true`)
    const checkTrend = async (gid, days = 14) => {
      const expected = await evaluate(`window.msgx.call('messages.recent',
        {view:'activity', activity_group:'${gid}', activity_days:${days}}).then(({activity:{trend}})=>
          trend.dates.map((d,i)=>d+'：'+trend.counts[i]+' 条').join('，'))`)
      await until(`(() => {
        const view=document.querySelector('${activity}'), chart=view?.querySelector('canvas');
        return view?.offsetWidth && chart?.offsetWidth && chart.getAttribute('aria-label')===${JSON.stringify(expected)}
          && chart.previousElementSibling.textContent.includes('${gid}')
          && view.querySelector('tr.msgx-selected-row')?.dataset.key==='${gid}'
          && document.querySelector('#page-messages .msgx-toolbar select option:checked[value="${gid}"]');
      })()`, '排行选中行、群下拉框与趋势曲线未同步到 '+gid)
    }
    assert.ok(await evaluate("[...document.querySelectorAll('.msgx-view-activity button')].find(b=>b.textContent==='退出所选群…').disabled"),
      '自动选出的趋势群不能成为默认退群对象')
    const defaultGroup = await evaluate(`document.querySelector('${activity} .msgx-selected-row').dataset.key`)
    await clickRow(defaultGroup, 'button')
    assert.ok(await evaluate(`!!document.querySelector('${activity}')?.offsetWidth`), '第一次点默认趋势群就跳离活跃榜')
    await checkTrend(defaultGroup)
    const otherGroup = defaultGroup === '90002' ? '90001' : '90002'
    await clickRow(otherGroup, 'td:nth-child(3)')
    await checkTrend(otherGroup)
    await evaluate(`const period=document.querySelector('${activity} select'); period.value='7'; period.dispatchEvent(new Event('change')); true`)
    // 连点不同群会产生在途查询，最后一行应决定图表和下一次点击的目标。
    await evaluate(`for (const gid of ['${defaultGroup}','${otherGroup}']) {
      document.querySelector('${activity} tr[data-key="'+gid+'"]').cells[2].click();
    } true`)
    await checkTrend(otherGroup,7)
    await capture('activity-selected-trend.png')
    // 等待真实自动刷新重绘，随后第二次点击仍应打开这个同名群。
    await evaluate(`new Promise((resolve,reject)=>{
      const body=document.querySelector('${activity} tbody');
      const observer=new MutationObserver(()=>{observer.disconnect();clearTimeout(timer);resolve(true)});
      const timer=setTimeout(()=>{observer.disconnect();reject(Error('未等到活跃榜自动刷新'))},9000);
      observer.observe(body,{childList:true});
    })`)
    await checkTrend(otherGroup,7)
    await clickRow(otherGroup, 'button')
    await until(`document.querySelector('.home-feed option:checked[value="${otherGroup}"]') &&
      [...document.querySelectorAll('.home-feed [data-identity=group]')].some(b=>b.dataset.id==='${otherGroup}')`, '再点同群未按群号打开主页')
    await capture('activity-group-messages.png')
    await click('.home-feed button','返回群活跃度')
    await checkTrend(otherGroup,7)
    await evaluate("const g=[...document.querySelectorAll('#page-messages .msgx-toolbar select')].find(s=>[...s.options].some(o=>o.value==='90002'));g.value='90002';g.dispatchEvent(new Event('change'));true")
    await click('.msgx-view-activity button','退出所选群…')
    await until("document.querySelector('dialog[open]')?.textContent.includes('正在向协议端核对')", '点击后未即时显示核对进度')
    await wait(()=>!!release,'未进入成员身份核对')
    await click('dialog[open] button','取消')
    release()
    await until("![...document.querySelectorAll('.msgx-view-activity button')].find(b=>b.textContent==='退出所选群…').disabled", '取消后按钮未恢复')
    assert.equal(writes.length,0)
    role = 'owner'
    await click('.msgx-view-activity button','退出所选群…')
    await until("document.querySelector('dialog[open]')?.textContent.includes('当前账号是群主')", '未在原页面说明群主限制')
    await click('dialog[open] button','关闭')
    assert.equal(writes.length,0)
    role = 'member'
    await evaluate(`${row}.cells[2].click(); true`)
    await checkTrend('90002',7)
    await clickRow('90002', 'button')
    await until("document.querySelector('#page-status .home-feed select option:checked[value=\"90002\"]') && document.querySelectorAll('.home-feed [data-identity=group]').length>0", '第二次点击未进入目标群主页')
    assert.ok(await evaluate("[...document.querySelectorAll('.home-feed [data-identity=group]')].every(b=>b.dataset.id==='90002')"))
    const previous = await history()
    await until("[...document.querySelectorAll('.home-feed button')].some(b=>b.textContent==='退出此群…' && !b.disabled)", '主页退群按钮未就绪')
    await click('.home-feed button','退出此群…')
    await until("document.querySelector('dialog[open]')?.textContent.includes('历史') && !!document.querySelector('dialog[open] input[type=checkbox]')", '未展示保留历史的确认')
    const confirm = "document.querySelector('dialog[open] .confirm-yes')"
    assert.ok(await evaluate(`${confirm}.disabled && document.querySelector('dialog[open]').textContent.includes('90002') && document.querySelector('dialog[open]').textContent.includes('100001')`))
    await capture('leave-confirm.png')
    await evaluate(`document.querySelector('dialog[open] input[type=checkbox]').click();${confirm}.click(); true`)
    await until("document.querySelector('.home-feed option:checked[value=\"90002\"]')?.textContent.includes('已退出') && [...document.querySelectorAll('.home-feed [role=status]')].some(n=>n.offsetHeight && n.textContent.includes('已退出'))", '已退出群的历史或结果未留在主页')
    assert.equal(await evaluate("[...document.querySelectorAll('.home-feed button')].find(b=>b.textContent==='已退出').disabled"),true)
    assert.deepEqual(await history(),previous)
    await capture('left-group-history.png')
    await click('.home-feed button','返回群活跃度')
    await until("!!document.querySelector('.msgx-view-activity tr[data-key=\"90001\"]') && !document.querySelector('.msgx-view-activity tr[data-key=\"90002\"]')", '活跃榜未移除已退出的群')
    // 在手机上退出与重新加入，只给模拟协议端改成员名单并推送本人通知。
    members.delete('90001')
    notice('group_decrease','90001',100001)
    await until(`${options}.then(gs=>gs.some(g=>g.group_id==='90001' && g.departed))`, '手机端退出未同步')
    members.set('90002','重新加入的群')
    notice('group_increase','90002',100001)
    await until(`${options}.then(gs=>gs.some(g=>g.group_id==='90002' && !g.departed && g.group_name==='重新加入的群'))`, '重新入群后仍标为退出')
    assert.deepEqual(writes,[{group_id:90002,is_dismiss:false}])
    // 新界面可能连到升级前仍在运行的服务。旧版预览缺少留存承诺，不能出现确认按钮。
    const legacy = await evaluate(`(async () => {
      const {mount} = await import('msgx://app/messages.js');
      const host = document.createElement('section');
      document.querySelector('#pages').append(host);
      const group = {group_id:'777', group_name:'旧服务测试群'};
      let confirmations = 0;
      const app = {state:{homeMessages:{group:'777', auto:false}}, notify(){}, async call(action) {
        if (action==='messages.recent') return {live:true, related_account:'100001', items:[], related:[], groups:[group]};
        if (action==='messages.group-status') return {result:null};
        if (action==='messages.group-preview') return {result:{kind:'leave', account:'100001', groups:[group],
          excluded:[], token:'legacy', message_count:1}};
        if (action==='messages.group-confirm') {confirmations++; return {result:null};}
        throw Error(action);
      }};
      const clean = mount(host, app, {listOnly:true});
      const settle = () => new Promise(resolve => setTimeout(resolve, 0));
      try {
        await settle();
        [...host.querySelectorAll('button')].find(b=>b.textContent==='退出此群…').click();
        await settle();
        const dialog = host.querySelector('dialog[open]');
        return {blocked:!!dialog?.textContent.includes('没有承诺保留历史'), canConfirm:!!dialog?.querySelector('.confirm-yes'), confirmations};
      } finally {clean(); host.remove();}
    })()`)
    assert.deepEqual(legacy,{blocked:true,canConfirm:false,confirmations:0})
    return '活跃榜首次点行切换折线、刷新后再点按群号进入主页、返回保留趋势、即时退群反馈、取消和群主拦截、历史留存、手机退群与重入通过'
  } finally {
    peer.close()
  }
}
