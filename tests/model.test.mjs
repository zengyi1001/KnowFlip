import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { desktopService } from '../integrations/dsh/index.js'
import { complete } from '../integrations/dsh/model.js'

const selection = { provider: 'fixture', model: 'paper-model', reasoningEffort: 'low' }
function context(events) {
  return {
    agentDefaultModel: { currentSelection: () => selection },
    llm: { async prepareCall(config, signal) {
      assert.deepEqual(config, { ...selection, maxTokens: 8192 })
      return { config, stream(options) {
        assert.equal(options.signal, signal)
        assert.equal(options.tools, undefined)
        assert.equal(options.sessionId, undefined)
        assert.equal(options.messages.length, 1)
        return events(JSON.parse(options.messages[0].content[0].text), options.system)
      } }
    } },
  }
}

test('reject incomplete, tool, reasoning-only and malformed model output', async () => {
  const text = { type: 'block-end', block: { type: 'text', text: '{"terms":[]}' } }
  const stop = { type: 'finish', reason: { kind: 'stop' } }
  for (const chunks of [
    [text], [text, { type: 'finish', reason: { kind: 'length' } }],
    [{ type: 'tool-call-delta' }, text, stop],
    [{ type: 'block-end', block: { type: 'reasoning', text: '{"terms":[]}' } }, stop],
    [{ type: 'block-end', block: { type: 'text', text: 'sorry' } }, stop],
    [text, stop, text],
  ]) {
    await assert.rejects(complete(context(() => chunks), selection, '{}', new AbortController().signal))
  }
})

test('overview repair separates abstract and body evidence from unrelated tasks', async () => {
  const batch = {paper_guide:[{title:'Abstract',passages:[{id:10000}]},{title:'Results',passages:[{id:10003}]}],retry_guide:true}
  const host = context((input,prompt) => {
    assert.deepEqual(input,batch)
    assert.match(prompt,/abstract_sources/)
    assert.match(prompt,/body_sources/)
    assert.doesNotMatch(prompt,/cards|CITATIONS/)
    const reply = {paper_guide:{text:'概述',abstract_sources:[10000],body_sources:[10003]},chapters:[{}]}
    return [
      { type:'block-end',block:{type:'text',text:JSON.stringify(reply)} },
      { type:'finish',reason:{kind:'stop'} },
    ]
  })
  assert.deepEqual(await complete(host,selection,JSON.stringify(batch),new AbortController().signal),
    {paper_guide:{text:'概述',sources:[10000,10003]}})
})

test('desktop bridge uses opted-in tools, caches reflow, never needs the DSH key', async t => {
  const py = execFileSync('python', ['-c', 'import sys;print(sys.executable)']).toString().trim()
  const data = execFileSync(py, ['-c', 'from paperflow.sample import example;import sys;sys.stdout.buffer.write(example())'])
  const calls = []
  const host = context(batch => {
    calls.push(batch)
    const reply = {
      paper_guide: batch.paper_guide && { text:'为什么星系中明亮的旋臂能长期保持舒展？如果旋臂始终由同一批恒星组成，不同半径上的恒星旋转速度不同，旋臂就会越缠越紧。文章从密度波理论出发，把旋臂理解为星系盘中密度较高的区域。恒星和气体可以穿过这些区域，就像车辆穿过拥堵路段。部分气体受到压缩后冷却、坍缩，形成明亮的年轻恒星。这一解释把旋臂的形态与恒星的形成联系起来，也说明为何观察年轻星团有助于辨认旋臂。', sources:batch.paper_guide.map(s=>s.passages[0].id) },
      terms: batch.terms?.map(t => ({ id:t.id, meaning:'天文术语' })),
      chapters: batch.chapters?.map(c => ({
        id:c.id,
        guide: c.id === 0
          ? { topic:'旋臂为什么难以保持舒展？', claim:'若旋臂由同一群恒星组成，多次旋转后会逐渐缠紧。', sources:[1] }
          : { topic:'本章解释了恒星形成的机制。', claim:'部分气体在压缩后冷却坍缩，形成明亮的年轻恒星。', sources:[2] },
        cards: c.id === 0 ? [{ sources:[1], question:'由同一群恒星构成的旋臂会怎样变化？', answer:'旋转多次后，旋臂会逐渐缠紧。' }] : [],
      })),
    }
    return [
      { type: 'block-end', block: { type: 'reasoning', text: 'do not export' } },
      { type: 'block-end', block: { type: 'text', text: JSON.stringify(reply) } },
      { type: 'finish', reason: { kind: 'stop' } },
    ]
  })
  const backend = desktopService(py, () => host)
  const proxy = createServer(backend.handler)
  t.after(() => { proxy.close(); backend.dispose() })
  await once(proxy.listen(0, '127.0.0.1'), 'listening')
  const url = 'http://127.0.0.1:' + proxy.address().port + '/readpetal/api/'
  async function run(query, key) {
    const headers = { 'content-type': 'application/pdf' }
    if (key) headers['x-paperflow-ai'] = key.repeat(32)
    const response = await fetch(url+'convert?'+query, { method:'POST', headers, body:data })
    const result = await response.json()
    assert.equal(response.status,200,result.error)
    return result
  }
  const all = 'summaries=1&flashcards=1&vocabulary=1'
  const local = await run(all)
  assert.equal(local.model,null)
  assert.equal(local.requires_model,true)
  assert.deepEqual(Object.keys(local.editions),['reading'])
  assert.equal(local.counts.summaries,0)
  assert.equal((await run('','a')).model,null)
  assert.equal(calls.length,0)
  const result = await run(all,'a')
  assert.equal(result.model.terms,4)
  assert.equal(result.model.summaries,2)
  assert.equal(result.model.paper_guide,'ready')
  assert.equal(result.model.cards,1)
  assert.equal(calls.length,1)
  const headers = {'x-document':result.id}
  const report = await (await fetch(url+'quality',{headers})).json()
  assert.equal(report.study.paper_guide.summary_ids.length,3)
  assert.equal(report.study.chapters[0].ai_summary,'旋臂为什么难以保持舒展？若旋臂由同一群恒星组成，多次旋转后会逐渐缠紧。')
  assert.equal(report.study.terms[0].source,'dsh')
  assert.equal(report.study.deck[0].answer,'旋转多次后，旋臂会逐渐缠紧。')
  assert.equal(report.study.deck.length,1)
  assert.ok(report.study.deck.every(c => c.source === 'dsh' && !c.question.includes('___')))
  assert.ok(!JSON.stringify(report).includes('do not export'))
  assert.equal((await run(all+'&size=15&reflow=1','a')).model.terms,4)
  const expired = await run(all+'&size=15&reflow=1','c')
  assert.deepEqual(expired.model.failures,['expired'])
  assert.equal(calls.length,1)
  await run(all,'b')
  assert.equal(calls.length,2)
  await run('vocabulary=1','b')
  assert.deepEqual(Object.keys(calls[2]),['terms'])
  host.agentDefaultModel.currentSelection = () => ({ ...selection, provider:'other' })
  const fallback = await run(all,'b')
  assert.equal(fallback.model.partial,true)
  assert.deepEqual(fallback.model.failures,['changed'])
  assert.equal(fallback.model.terms,0)
  assert.equal(fallback.counts.summaries,0)
  assert.deepEqual(Object.keys(fallback.editions),['reading'])
  assert.equal(calls.length,3)
  host.agentDefaultModel.currentSelection = () => selection
  const removed = await fetch(url+'model',{ method:'DELETE', headers:{ 'x-paperflow-ai':'b'.repeat(32) } })
  assert.equal(removed.status,204)
  await run(all,'b')
  assert.equal(calls.length,4)
})

test('structured DeepSeek calls bound reasoning to this call without changing the host selection',async () => {
  const selected = { provider:'deepseek-account', model:'fixture', reasoningEffort:'high' }
  const host = { llm: { async prepareCall(config) {
    assert.equal(config.reasoningEffort,'off')
    assert.equal(config.maxTokens,8192)
    return { config, stream() { return [
      { type:'block-end', block:{type:'text',text:'{"chapters":[]}'} },
      { type:'finish', reason:{kind:'stop'} }
    ] } }
  } } }
  const reply = await complete(host,selected,'{}',new AbortController().signal)
  assert.deepEqual(reply.chapters,[])
  assert.equal(selected.reasoningEffort,'high')
})

test('media guides require explicit opt-in and cite timed text without sending source URLs', async t => {
  const python = execFileSync('python', ['-c', 'import sys;print(sys.executable)']).toString().trim()
  const calls = []
  const host = context(batch => {
    calls.push(batch)
    return [
      {type:'block-end',block:{type:'text',text:JSON.stringify({chapters:[{id:0,guide:{
        topic:'这段讨论如何判断因果关系。',claim:'找到相关性之后还应当检查其他证据。',sources:[0],
      }}]})}},
      {type:'finish',reason:{kind:'stop'}},
    ]
  })
  const backend = desktopService(python, () => host)
  const proxy = createServer(backend.handler)
  t.after(() => { proxy.close(); backend.dispose() })
  await once(proxy.listen(0,'127.0.0.1'),'listening')
  const url = 'http://127.0.0.1:' + proxy.address().port + '/readpetal/api/'
  const source = {title:'证据与推理',url:'https://www.youtube.com/watch?v=ABCDEFGHIJK',
    origin:'字幕',lines:[[65,'相关性不足以证明因果关系，还需要进一步的证据。']]}
  const form = new FormData()
  form.append('document',new Blob([JSON.stringify(source)],{type:'application/vnd.readpetal.transcript+json'}),'episode')
  const generate = async headers => {
    const r = await fetch(url+'convert?summaries=1',{method:'POST',headers,body:form})
    const data = await r.json()
    assert.equal(r.status,200,data.error)
    return data
  }
  assert.equal((await generate({})).requires_model,true)
  assert.equal(calls.length,0)
  const granted = {'X-PaperFlow-AI':'f'.repeat(32)}
  const data = await generate(granted)
  assert.equal(data.model.summaries,1)
  assert.equal(calls[0].media,source.title)
  assert.ok(!JSON.stringify(calls).includes('youtube'))
  const report = await (await fetch(url+'quality',{headers:{'X-Document':data.id}})).json()
  assert.equal(report.study.evidence[0].time,'01:05')
  assert.equal(report.study.evidence[0].text,source.lines[0][1])
  await generate(granted)
  assert.equal(calls.length,1)
})

test('duet bridge separates instructions from material and rejects unrelated output', async () => {
  let seen
  const host=context(batch=>{
    seen=batch
    return [{type:'block-end',block:{type:'text',text:'{"question":"问什么？","ids":[4,7],"extra":"hidden"}'}},
      {type:'finish',reason:{kind:'stop'}}]
  })
  const input={duet:'plan',instruction:'选择两条相关的细节',material:{notes:['example']}}
  const run=duet=>complete(host,selection,JSON.stringify({...input,duet}),new AbortController().signal)
  assert.deepEqual(await run('plan'),{question:'问什么？',ids:[4,7]})
  assert.deepEqual(seen,input.material)
  await assert.rejects(run('review'))
})

test('duet plan and review carry independent direction metadata', async () => {
  const direction = {genre:'综合',tone:'平实',sections:['轻松','严肃']}
  const cues = [{id:1, cue:'sigh', boundary:1}]
  const host = context(() => [
    {type:'block-end',block:{type:'text',text:JSON.stringify({
      question:'新旧生活', ids:['童年','维权'], direction, turns:[], cues, extra:'ignored'
    })}},
    {type:'finish',reason:{kind:'stop'}},
  ])
  const run = duet => complete(host,selection,JSON.stringify({duet,instruction:'判断基调',material:{}}),new AbortController().signal)
  assert.deepEqual(await run('plan'), {question:'新旧生活',ids:['童年','维权'],direction})
  assert.deepEqual(await run('review'), {title:undefined,turns:[],cues})
  assert.deepEqual(await run('compose'), {title:undefined,turns:[]})
})

test('a podcast checkpoint binds the route without using the provider and shares the retry budget', async t => {
  const { request } = await import('node:http')
  const { mkdtemp, rm } = await import('node:fs/promises')
  const { studyBridge } = await import('../integrations/dsh/model.js')
  const dir = await mkdtemp('/tmp/knowflip-model-')
  const socketPath = dir+'/model.sock'
  let calls=0
  const host = context(() => {
    calls++
    return [{type:'block-end',block:{type:'text',text:'{"points":[]}'}},{type:'finish',reason:{kind:'stop'}}]
  })
  const bridge = studyBridge(socketPath,()=>host)
  t.after(async()=>{bridge.dispose();await rm(dir,{recursive:true,force:true})})
  const key = 'c'.repeat(32)
  bridge.allow(key)
  const ask = batch=>new Promise((resolve,reject)=>{
    const req=request({socketPath,method:'POST',path:'/'},res=>{
      let data=''
      res.on('data',v=>{data+=v})
      res.on('end',()=>resolve(JSON.parse(data)))
    })
    req.on('error',reject)
    req.end(JSON.stringify({key,batch}))
  })
  const route = await ask({duet:'checkpoint-route'})
  assert.match(route.route,/^[0-9a-f]{64}$/)
  assert.equal(calls,0)
  const batch=i=>({duet:'extract',instruction:'test',material:{i}})
  for(let i=0;i<120;i++) assert.deepEqual(await ask(batch(i)),{points:[]})
  assert.deepEqual(await ask(batch(119)),{points:[]})
  assert.equal((await ask(batch(120))).failure,'budget')
  assert.equal(calls,120)
  host.agentDefaultModel.currentSelection = () => ({...selection,model:'changed'})
  assert.equal((await ask({duet:'checkpoint-route'})).failure,'changed')
})
