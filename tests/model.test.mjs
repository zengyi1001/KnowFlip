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
        return events(JSON.parse(options.messages[0].content[0].text))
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
  assert.equal((await run(all+'&size=15','a')).model.terms,4)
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
