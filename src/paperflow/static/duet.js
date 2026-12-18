// The audio belongs to the source, independently of PDF layout and study options.
const duetPanel = $('#duet');
const player = $('#duet-player');
const duetRun = $('#duet-run');
const duetStatus = $('#duet-progress');
let currentDuet = null;
let duetRequest;
let pendingEdits;
let retryDraft;
// Single-use consent follows one paper only. Never serialize it in a project.
let paperPermit = null;
// Only workflow labels, counters and timestamps travel with a saved clip.
// Keep the journal out of the script sent back to the model or speech service.
const production = $('#production');
const productionLog = $('#production-events');
let timeline = [];
let productionClock;
const phases = {source:'读原文', script:'编稿核对', voice:'双人配音', verify:'检查音频'};
function productionEvent(phase, text, kind='step') {
  return {phase,text,kind,at:Date.now()};
}
function showProduction(events, limitToScript=false, message='') {
  clearInterval(productionClock);
  timeline = events;
  const row = events.at(-1);
  production.hidden = !row;
  if (!row) {
    production.open = false;
    $('#production-current').textContent = $('#production-note').textContent = '';
    productionLog.replaceChildren();
    return;
  }
  const final = ['error','cancel','done','pause'].includes(row.kind);
  const phase = row.phase;
  const state = row.kind==='done' ? 'done' : final ? 'stopped' : 'running';
  production.dataset.state = state;
  const label = state==='stopped' ? phases[phase]+' · '+row.text : row.text;
  const current = $('#production-current');
  if (current.textContent!==label) current.textContent = label;
  $('#production-note').textContent = message;
  const start = events.findLast(e=>e.kind==='start' || e.kind==='resume') || events[0];
  $('#production-time').title = '本次用时，自动续跑后重新计时';
  const tick = () => {
    const seconds = Math.max(0, Math.floor(((final ? row.at : Date.now())-start.at)/1000));
    $('#production-time').textContent = duetTime(seconds);
  };
  tick();
  if (!final) productionClock = setInterval(tick,1000);
  const keys = Object.keys(phases).filter(k=>!(limitToScript && ['voice','verify'].includes(k)) &&
    !(k==='source' && start.phase==='script'));
  const steps = $('#production-steps');
  const stage = keys.indexOf(phase);
  steps.replaceChildren(...keys.map((k,i)=>{
    const item = el('span',phases[k]);
    item.setAttribute('role','listitem');
    const done = state==='done' || i<stage;
    item.dataset.step = done ? 'done' : phase===k ? state : 'pending';
    const status = done ? '已完成' : phase!==k ? '待处理' : final ? '已停止' : '进行中';
    item.setAttribute('aria-label',phases[k]+'，'+status);
    if (!done && phase===k) item.setAttribute('aria-current','step');
    return item;
  }));
  const rows = [...events].reverse();
  const wasTop = productionLog.scrollTop === 0;
  const previousHeight = productionLog.scrollHeight;
  productionLog.replaceChildren(...rows.map(event=>{
    const li = el('li');
    const time = new Date(event.at);
    const stamp = el('time',time.toTimeString().slice(0,8));
    stamp.dateTime = time.toISOString();
    stamp.title = time.toLocaleString();
    li.append(stamp,el('span',event.text));
    return li;
  }));
  if (!wasTop && production.open) productionLog.scrollTop += productionLog.scrollHeight - previousHeight;
}
function waitingForPaper() {
  if (paperPermit?.source && !duetRequest) {
    const pending = !$('#pending').hidden;
    showProduction([productionEvent('source', pending ? '等待应用阅读设置' : '等待阅读版就绪…','start')],!paperPermit.revision);
  }
}

const paperPodcast = $('#study-audio');
if (paperPodcast) {
  paperPodcast.onchange = () => {
    if (paperPermit) showProduction([]);
    paperPermit = null;
    syncDuet();
    if (paperPodcast.checked && duetPanel.dataset.mode && !currentDuet) confirmDuet(null,true);
  };
  syncDuet();
}
$('#duet-retry').onclick = ()=>confirmDuet(retryDraft);


function includeDuet(record, clip) {
  record.payload.duet = clip;
  record.info.duet = true;
  record.info.scriptOnly = !clip.audio;
  record.info.duetBytes = (clip.audio?.size || 0) + new Blob([JSON.stringify([clip.script,clip.timeline])]).size;
  record.info.bytes += record.info.duetBytes;
}

function downloadScript(clip) {
  const {script} = clip;
  const lines = [script.title, '中文双人对谈 · AI 改编，请核对原文'];
  const chapters = new Map(script.chapters?.map(c=>[c.index,c.title]));
  for (const [i,t] of script.turns.entries()) {
    if (chapters.has(i)) lines.push('',chapters.get(i));
    const stamp = Number.isFinite(t.start) ? '['+duetTime(t.start)+'] ' : '';
    lines.push('',stamp+t.speaker+'声　'+t.text);
    const refs = (t.sources||[]).map(id=>script.evidence?.[id]).filter(Boolean);
    const sources = [...new Set(refs.map(row=>row.page ? '第 '+row.page+' 页' : '原节目 '+duetTime(row.time)))];
    if (sources.length) lines.push('出处　'+sources.join('、'));
  }
  const txt = new Blob(['\ufeff',lines.join('\n')],{type:'text/plain;charset=utf-8'});
  savePdf(txt,script.title.replace(/[\\/:*?"<>|]/g,' ')+' - 中文对谈稿.txt',null);
}

function downloadDuet(clip) {
  if (!clip.audio) return downloadScript(clip);
  savePdf(clip.audio, clip.script.title.replace(/[\\/:*?"<>|]/g,' ') + '.mp3', null);
}

function playTurn(turn) {
  player.currentTime = turn.start;
  $('#duet-notes').close();
  player.focus();
  player.play().catch(()=>{ duetStatus.textContent = '请点击播放器继续试听。'; });
}

function displayDuet(clip) {
  pendingEdits = null;
  currentDuet = clip;
  player.pause();
  if (player.src) URL.revokeObjectURL(player.src);
  player.removeAttribute('src');
  $('#duet-output').hidden = !clip;
  const spoken = !!(clip?.audio || clip?.demo);
  player.hidden = $('#transport').hidden = !spoken;
  $('#cast-heading').textContent = !clip ? '中文双人播客' : spoken ? '播客试听' : '中文对谈稿';
  $('#listen').textContent = spoken ? '播客试听' : '查看对谈稿';
  $('#audio-kind').textContent = clip?.demo ? '示例节目 · 合成声音' : clip ? (spoken ? '中文对谈 · 合成声音' : '中文对谈稿 · 尚未配音') : '';
  $('#script-download').hidden = !!clip?.demo;
  const excerpt = $('#script-excerpt');
  excerpt.hidden = !clip || spoken;
  excerpt.replaceChildren();
  if (!excerpt.hidden) {
    for (const t of clip.script.turns.slice(0,3)) {
      const row = el('p');
      row.append(el('b',t.speaker+'声'),document.createTextNode(t.text));
      excerpt.append(row);
    }
  }
  $('#audio-intro').hidden = !!clip;
  $('#duet-download').hidden = !clip?.audio || !!clip.demo;
  if (clip && !clip.demo) {
    for (const input of duetPanel.querySelectorAll('input')) {
      if (input.value===clip.script[input.name]) input.checked=true;
    }
  }
  syncDuet();
  const contents = $('#duet-chapters');
  const chapters = clip?.script.chapters || [];
  const review = $('#duet-review');
  const flagged = clip?.script.review_sections || [];
  const reviewAll = flagged.length === chapters.length;
  if (review) {
    review.hidden = !flagged.length;
    const which = reviewAll ? '各节' : '第 ' + flagged.join('、') + ' 节';
    review.textContent = which + '有部分内容需要复核，可在「对话与出处」查看原稿。';
  }
  if (contents) {
    contents.hidden = !spoken || chapters.length === 0;
    contents.open = true;
    const links = contents.querySelector('div');
    links.replaceChildren();
    contents.querySelector('summary').textContent = '话题目录 · ' + chapters.length + ' 节';
    for (const [i,{index,title}] of (spoken ? chapters : []).entries()) {
      const turn = clip.script.turns[index];
      const button = action('',()=>playTurn(turn));
      button.append(el('span',duetTime(turn.start)),el('span',title + (!reviewAll && flagged.includes(i+1) ? ' · 待核对' : '')));
      links.append(button);
    }
  }
  if (clip) {
    $('#duet-title').textContent = clip.script.title;
    if (spoken) player.src = clip.demo ? './api/example/mp3' : URL.createObjectURL(clip.audio);
  }
  player.load();
}

function startQueuedDuet() {
  if (!paperPermit || paperPermit.source !== file || !result || !$('#pending').hidden) return;
  const {revision} = paperPermit;
  paperPermit = null;
  syncDuet();
  if (paperPodcast.checked && result.paper && !duetRequest && revision === audioConfig.revision) {
    createDuet(null,revision);
  } else showProduction([productionEvent('source','未能启动，请检查论文与配音设置','error')],!revision);
}

function resetDuet(source, saved, restored=false) {
  if (paperPodcast) {
    if (source && !restored && paperPermit && !paperPermit.source) paperPermit.source = source;
    else paperPermit = null;
    paperPodcast.checked = !!(saved || paperPermit);
  }
  duetRequest?.abort();
  duetRequest = null;
  duetStatus.textContent = '';
  retryDraft = null;
  $('#duet-consent').close();
  $('#duet-notes').close();
  $('#duet-turns').replaceChildren();
  if (paperPodcast && saved) {
    paperPodcast.checked = true;
    $('[aria-controls="study"]').click();
  }
  displayDuet(saved || null);
  showProduction(saved?.timeline || [],!!saved?.scriptOnly);
  $('#transcript-download').hidden = !isTranscript(source);
  showPlayer(!!saved || (mediaSpace && !source));
}

function duetTime(seconds) {
  return Math.floor(seconds/60) + ':' + String(Math.floor(seconds%60)).padStart(2,'0');
}

$('#script-download').onclick = () => downloadScript(currentDuet);
$('#duet-download').onclick = () => downloadDuet(currentDuet);
$('#duet-text').onclick = () => {
  const {turns,evidence,credit} = currentDuet.script;
  const spoken = !!(currentDuet.audio || currentDuet.demo);
  $('#duet-revoice').textContent = duetPanel.dataset.mode==='script' ? '应用修改' : '重新配音';
  const list = $('#duet-turns');
  list.replaceChildren();
  $('#duet-edit-actions').hidden = currentDuet.demo || !!duetRequest || !duetPanel.dataset.mode;
  $('#duet-edit').textContent = '修改台词';
  $('#duet-revoice').hidden = true;
  const headings = new Map((currentDuet.script.chapters || []).map(c=>[c.index,c.title]));
  for (const [index,turn] of turns.entries()) {
    if (headings.has(index)) list.append(el('h3',headings.get(index)));
    const item = el('article');
    const play = spoken ? action(duetTime(turn.start) + ' · ' + turn.speaker + '声', () => playTurn(turn)) : el('b',turn.speaker+'声');
    const source = el('details');
    source.append(el('summary', mediaSpace ? '原节目文字稿' : '论文原文'));
    for (const id of turn.sources) {
      const row = evidence[id];
      const quote = el('p',row.text);
      quote.lang = currentDuet.script.source_language || 'en';
      const label = row.page ? '论文第 '+row.page+' 页' : '原节目 · '+duetTime(row.time);
      const ref = row.page && result?.report ? action(label,()=>{
        $('#duet-notes').close();
        original(row.page);
      }) : el('small',label);
      if (!row.page && result?.report?.media) {
        const link = mediaReference(row.time);
        if (link) source.append(link);
        if (row.url?.startsWith('https://')) {
          const external = el('a', '打开原节目');
          external.href = row.url;
          external.target = '_blank';
          external.rel = 'noopener noreferrer';
          source.append(external);
        }
      }
      source.append(ref,quote);
    }
    item.append(play,el('p',turn.text),source);
    if (turn.similarity != null && turn.similarity < .76) item.append(el('small','这句发音可能不准，请结合台词复核。'));
    list.append(item);
  }
  if (credit) list.append(el('small',credit));
  $('#duet-notes').showModal();
  if (pendingEdits && !duetRequest) $('#duet-edit').click();
};

$('#duet-edit').onclick = () => {
  const editing = $('#duet-revoice').hidden;
  $('#duet-revoice').hidden = !editing;
  $('#duet-edit').textContent = editing ? '撤销修改' : '修改台词';
  if (!editing) pendingEdits = null;
  const rows = document.querySelectorAll('#duet-turns article');
  rows.forEach((row,i) => {
    const text = row.querySelector(':scope > p');
    text.hidden = editing;
    row.querySelectorAll('button').forEach(b=>b.disabled=editing);
    if (!editing) return row.querySelector('textarea').remove();
    const input = el('textarea');
    input.value = pendingEdits?.turns[i].text ?? text.textContent;
    input.maxLength = 86;
    input.rows = 3;
    input.setAttribute('aria-label',currentDuet.script.turns[i].speaker + '声，第 ' + (i+1) + ' 句台词');
    text.after(input);
  });
  if (editing) rows[0].querySelector('textarea').focus();
};
$('#duet-revoice').onclick = () => {
  const {title, turns, full, chapters, review_sections} = currentDuet.script;
  const inputs = document.querySelectorAll('#duet-turns textarea');
  const draft = {title, full, chapters, review_sections, turns:turns.map((t,i)=>({speaker:t.speaker,sources:t.sources,text:inputs[i].value.trim()}))};
  $('#duet-notes').close();
  pendingEdits = draft;
  confirmDuet(draft);
};

// Only repeat the read. Re-posting /duet could create another paid job.
async function pollDuet(job, signal, status=duetStatus) {
  for (let attempt=0; ; attempt++) {
    try {
      const response = await checked(await fetch('./api/import/job',{headers:{'X-Document':job},signal}));
      return {status:response.status, data:await response.json()};
    } catch (error) {
      signal.throwIfAborted();
      if (error.status===404) throw new Error('任务已中断。请用相同内容和设置再次生成，继续未完成的进度。');
      if (attempt>=5 || !(error instanceof TypeError || error instanceof SyntaxError || error.status>=500)) throw error;
      status.textContent = '暂时无法读取进度，正在重新连接…';
      $('#production-note').textContent = status.textContent;
      await new Promise(resolve=>setTimeout(resolve,Math.min(8000,1000 * 2**attempt)));
      signal.throwIfAborted();
    }
  }
}

async function createDuet(draft=null, audioRevision) {
  if (!file || (!mediaSpace && !result?.paper) || duetRequest) return;
  const material = result?.paper;
  const style = draft?.style || (draft && currentDuet?.script.style) || $('#duet [name=style]:checked').value;
  const speed = $('#duet [name=speed]:checked').value;
  const source = file;
  const controller = new AbortController();
  const {signal} = controller;
  duetRequest = controller;
  if (paperPodcast) {
    paperPodcast.checked = true;
    $('[aria-controls="study"]').click();
  }
  const key = !draft && ['dsh','script'].includes(duetPanel.dataset.mode)
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('') : null;
  const headers = {'Content-Type':'application/json','X-Document':'duet'};
  if (key) headers['X-PaperFlow-AI'] = key;
  syncDuet();
  duetStatus.textContent = '准备节目原稿…';
  const scriptOnly = duetPanel.dataset.mode==='script';
  const earlier = draft ? (currentDuet?.timeline || []).slice(-256) : [];
  const initial = productionEvent(draft?'script':'source',draft?'正在检查对谈稿…':'正在准备原文…','start');
  production.open = false;
  showProduction([...earlier, initial],scriptOnly);
  let checkpoint = '';
  function updateProgress(rows, label) {
    if (!rows?.length) return;
    const last = rows.at(-1);
    const key = [rows.length,last.at,last.text,last.kind].join('/');
    if (checkpoint===key) return;
    checkpoint = key;
    showProduction([...earlier,...rows],scriptOnly,label);
  }
  function stopProgress(text,kind,reason='') {
    showProduction([...timeline,productionEvent(timeline.at(-1)?.phase || 'source',text,kind)],scriptOnly,reason);
  }
  let job, grantReleased = false;
  const stop = () => {
    if (signal.aborted && duetRequest===controller && signal.reason!=='pause' && timeline.at(-1)?.kind!=='cancel') {
      stopProgress('已取消','cancel');
    }
    if (job) fetch('./api/import/job'+(signal.aborted && signal.reason!=='pause' ? '' : '?pause=1'),{method:'DELETE',headers:{'X-Document':job},keepalive:true}).catch(()=>{});
    job = null;
    if (key && !grantReleased) fetch('./api/model',{method:'DELETE',headers:{'X-PaperFlow-AI':key},keepalive:true}).catch(()=>{});
    grantReleased = true;
  };
  signal.addEventListener('abort',stop,{once:true});
  try {
    const input = mediaSpace ? JSON.parse(await source.text()) : {paper:material};
    let revision;
    if (draft) {
      const {title,turns,full,chapters,review_sections,direction} = draft;
      revision = {title,turns,full,chapters,review_sections,direction};
    }
    const body = JSON.stringify({...input,style,speed,draft:revision,audio_revision:audioRevision});
    signal.throwIfAborted();
    const start = await checked(await fetch('./api/duet',{method:'POST',headers,body}));
    ({job} = await start.json());
    if (!job) throw new Error('任务未能启动，请重试。');
    for (;;) {
      signal.throwIfAborted();
      const {status,data} = await pollDuet(job,signal);
      signal.throwIfAborted();
      $('#production-note').textContent = data.error || '';
      updateProgress(data.timeline,data.error);
      if (status===202) {
        if (!data.timeline?.length && data.progress) $('#production-current').textContent = data.progress;
        duetStatus.textContent = data.progress;
        await new Promise(resolve=>setTimeout(resolve,850));
        continue;
      }
      if (!data.script || (!data.mp3 && !data.script_only && !data.error)) throw new Error('生成结果不完整，请重试。');
      retryDraft = data.error ? data.script : null;
      const audio = data.mp3 ? new Blob([Uint8Array.from(atob(data.mp3),c=>c.charCodeAt(0))],{type:'audio/mpeg'}) : null;
      $('#duet-notes').close();
      if (!data.timeline?.length) {
        stopProgress(data.error?'本次生成未完成':audio?'播客生成完成':'对谈稿生成完成',data.error?'error':'done',data.error);
      }
      displayDuet({audio,script:data.script,timeline,scriptOnly});
      showPlayer(true);
      // Never mutate a previously saved version or one that is being saved.
      const previous = result?.project;
      if (previous) {
        const info = {...previous.info,id:crypto.randomUUID(),created:Date.now(),
          bytes:previous.info.bytes-(previous.info.duetBytes || previous.payload.duet?.audio?.size || 0)};
        const record = {info,payload:{...previous.payload}};
        includeDuet(record,currentDuet);
        result.project = record;
        if (!previous.saved && !previous.saving && !previous.payload.duet) recent.delete(previous.info.id);
        remember(record);
        updateSave();
        saveStatus('');
        if (projectsDialog.open) listProjects();
      }
      notifyReady();
      duetStatus.textContent = data.error || (!audio ? '对谈稿已生成，可核对出处、导出或保存项目。' : '对谈已生成 · ' + duetTime(data.script.duration) + '。' +
        (previous ? '保存项目可保留音频。' : '请下载 MP3 保留音频。'));
      break;
    }
  } catch (err) {
    if (!signal.aborted && duetRequest===controller) {
      duetStatus.textContent = err instanceof TypeError ? '工作台连接中断，请重试。' : err.message;
      if (err.timeline?.length) updateProgress(err.timeline,duetStatus.textContent);
      else stopProgress('生成中断','error',duetStatus.textContent);
    }
  } finally {
    signal.removeEventListener('abort',stop);
    stop();
    if (duetRequest===controller) {
      duetRequest = null;
      syncDuet();
    }
  }
}

duetRun.onclick = () => {
  if (duetRequest) {
    duetRequest.abort();
    duetStatus.textContent = '已取消。';
  } else if (file) confirmDuet();
};
const settingsDialog = $('#settings-dialog');
let audioConfig = JSON.parse(settingsDialog?.dataset.config || '{}');
function confirmDuet(draft,automatic=false) {
  if (draft && !audioConfig.revision) return createDuet(draft);
  const {revision,base_url,model,protocol} = audioConfig;
  $('#consent-title').textContent = draft ? '使用当前稿件配音？' : revision ? '编稿并生成播客？' : '使用 DSH 编写对谈稿？';
  const consent = $('#duet-consent');
  const source = file;
  $('#consent-auto').hidden = !automatic;
  if (automatic) {
    $('#consent-title').textContent = revision ? '自动生成论文解读播客？' : '自动生成中文对谈稿？';
    $('#consent-auto').textContent = (source ? '仅处理当前论文。' : '仅处理接下来导入的一篇论文。') +
      (revision ? '阅读版就绪后自动编稿并配音。' : '尚未配置音频模型，本次只生成对谈稿。');
  }
  const cancel = () => {
    if (automatic && source === file) {
      paperPodcast.checked = false;
      syncDuet();
    }
  };
  consent.oncancel = cancel;
  $('#duet-consent .dismiss').onclick = () => { cancel(); consent.close(); };
  $('#consent-model').hidden = !!draft;
  const voice = $('#consent-voice');
  voice.hidden = !revision;
  const count = draft && protocol==='speech' ? '共 '+(draft.turns.length+1)+' 次请求，含片尾声明。' : '';
  voice.textContent = revision ? (draft ? '本次不调用 DSH 编稿。' : '') +
    '台词和播音参数将发送至 '+base_url+'，由 '+model+' 配音。'+count+'服务可能按用量收费。' : '';
  $('#duet-allow').textContent = automatic && !file ? '开启自动生成' : draft ? '确认配音' : '确认并生成';
  $('#duet-allow').onclick = () => {
    consent.close();
    if (source !== file || revision !== audioConfig.revision) return cancel();
    if (!automatic) return createDuet(draft,revision);
    paperPermit = {source,revision};
    if (!result || !$('#pending').hidden) waitingForPaper();
    syncDuet();
    startQueuedDuet();
  };
  $('#duet-consent').showModal();
}
window.addEventListener('pagehide',()=>duetRequest?.abort('pause'));

function syncDuet() {
  const configured = !!duetPanel.dataset.mode;
  const writing = duetPanel.dataset.mode==='script';
  const busy = !!duetRequest;
  const clip = currentDuet?.demo ? null : currentDuet;
  const hasSource = !!file && (mediaSpace || !!result?.paper);
  duetPanel.hidden = !!paperPodcast && !paperPodcast.checked;
  if (paperPodcast) {
    paperPodcast.disabled = busy;
    $('#duet-hint').textContent = !configured ? '查看本机播客组件状态' :
      paperPermit && !file ? (writing ? '导入下一篇论文后自动编稿' : '导入下一篇论文后自动编稿并配音') :
      paperPermit ? '阅读版就绪后自动开始，无需再次点击' :
      !file ? '开启后随下一篇论文自动生成' :
      !paperPodcast.checked ? '将论文讲成中文双人对谈' :
      writing ? '先生成中文对谈稿，配置音频模型后可配音' :
      busy ? '正在生成，可继续阅读论文' : '根据论文原文编稿，确认后才调用模型';
    updateStudyBadge();
  }
  $('#duet-retry').hidden = writing || !retryDraft || busy || !hasSource;
  $('#voice-from-script').hidden = !configured || writing || !clip || !!clip.audio || busy || !hasSource || !!retryDraft;
  $('#voice-settings').hidden = !configured;
  duetRun.hidden = !configured || !!(paperPodcast && (!file || paperPermit));
  duetRun.disabled = !busy && !hasSource && (mediaSpace || !!file);
  duetRun.textContent = busy ? '取消生成' : writing ? (clip ? '重新编写对谈稿' : '生成中文对谈稿') : clip ? '重新编稿并配音' : mediaSpace ? '生成中文播客' : '生成解读播客';
  if (paperPodcast && !busy) {
    if (!result) duetRun.textContent = '等待读取论文正文';
    else if (!result.paper) duetRun.textContent = '请先重新生成阅读版';
  }
  for (const field of duetPanel.querySelectorAll('fieldset')) {
    field.hidden = !configured || (writing && field.id==='pace-choice');
    field.disabled = busy;
  }
  const pace = $('#duet [name=speed]:checked').value;
  const style = $('#duet [name=style]:checked').value;
  const reuse = !writing && clip?.audio && pace !== (clip.script.speed || 'normal') && style === (clip.script.style || 'professional');
  $('#duet-retime').hidden = !configured || busy || !hasSource || !reuse;
  if (reuse && !busy) duetRun.hidden = true;
  $('#listen').hidden = !clip;
  $('#read').hidden = !file;
}
duetPanel.onchange = syncDuet;
$('#voice-from-script').onclick = ()=>confirmDuet(currentDuet.script);
$('#duet-retime').onclick = () => {
  confirmDuet(currentDuet.script);
};

function showPlayer(on) {
  if (!on) player.pause();
  if (on && preview.classList.contains('expanded')) expand(false);
  preview.hidden = on;
  $('#listen-panel').hidden = !on;
  $('.go').href = on ? '#listen-panel' : '#preview';
  $('.go').textContent = on ? (currentDuet?.audio || currentDuet?.demo ? '前往播客试听' : currentDuet ? '查看对谈稿' : '查看播客介绍') : mediaSpace ? '查看文字稿' : '查看阅读预览';
}
$('#read').onclick = () => {
  showPlayer(false);
  if (mediaSpace && edition!=='reading') selectEdition('reading');
  $('#listen').focus();
};
$('#listen').onclick = () => {
  showPlayer(true);
  (player.hidden ? $('#duet-text') : player).focus();
};

function mediaReference(seconds) {
  const stamps = result.report.outputs.reading.timestamps;
  let best;
  for (const [page,rows] of Object.entries(stamps || {})) {
    for (const [,,time] of rows) {
      const t = time.split(':').reduce((n,x)=>n*60+Number(x),0);
      if (t <= seconds && (!best || t > best.t)) best = {page,t};
    }
  }
  if (!best) return null;
  return action('查看对应文字稿',()=>{
    $('#duet-notes').close();
    jump('reading',Number(best.page));
  });
}
$('#transcript-download').onclick = async () => {
  const source = file;
  try {
    const {title,lines,url} = JSON.parse(await source.text());
    const text = [title,url,'',...lines.map(([t,line])=>'['+duetTime(t)+'] '+line)].join('\n');
    if (source===file) savePdf(new Blob([text],{type:'text/plain;charset=utf-8'}),source.name+'.txt',null);
  } catch {
    showError('无法读取文字稿，请重新导入。');
  }
};
const demo = $('#demo-play');
if (demo) demo.onclick = async () => {
  demo.disabled = true;
  try {
    const script = await (await checked(await fetch('./api/example/json'))).json();
    if (file) return;
    displayDuet({demo:true,script});
    player.focus();
    await player.play();
  } catch {
    duetStatus.textContent = currentDuet?.demo ? '请点击播放器继续试听。' : '示例暂时不可用，仍可导入自己的节目。';
  } finally {
    demo.disabled = false;
  }
};

// Use a second same-origin document so that the two readers retain independent
// file inputs, abort controllers, modal state, playback position and PDF caches.
let frameReady;
function mediaWorkspace() {
  const frame = $('#media-space');
  if (!frameReady) frameReady = new Promise((resolve,reject)=>{
    frame.onload = () => {
      if (frame.contentWindow.openProject) resolve(frame.contentWindow);
      else {
        frameReady = null;
        reject(new Error('加载失败，请重试。'));
      }
    };
    frame.src = './?workspace=media';
  });
  return frameReady;
}

function notifyReady() {
  (shell || window.knowFlip)?.ready(mediaSpace);
}

if (mediaSpace) {
  resetDuet(null,null);
} else {
  const frame = $('#media-space');
  const pane = $('#workspace');
  const paperTab = $('#paper-tab'), mediaTab = $('#media-tab');
  const positions = [0,0];
  let active = false;
  function activate(media) {
    if (active === media) return;
    positions[Number(active)] = window.scrollY;
    if (media) player.pause();
    else frame.contentWindow.document.querySelector('audio')?.pause();
    active = media;
    paperTab.setAttribute('aria-pressed',!media);
    mediaTab.setAttribute('aria-pressed',media);
    const target = media ? mediaTab : paperTab;
    target.classList.remove('ready');
    target.removeAttribute('aria-label');
    pane.hidden = media;
    frame.hidden = !media;
    $('.skip').href = media ? '#media-space' : '#workspace';
    window.scrollTo(0,positions[Number(media)]);
  }
  function ready(media) {
    if (projectsDialog.open) listProjects();
    if (active===media) return;
    const tab = media ? mediaTab : paperTab;
    tab.classList.add('ready');
    tab.setAttribute('aria-label',tab.textContent+'，有新结果');
  }
  window.knowFlip = {recent,dialog:projectsDialog,activate,ready,refresh(){ if(projectsDialog.open) listProjects(); }};
  paperTab.onclick = ()=>activate(false);
  mediaTab.onclick = ()=>{
    activate(true);
    mediaWorkspace().catch(error=>{ activate(false); showError(error.message); });
  };
}

// Keep natural playback rate separate from changing the synthesis settings.
$('#back15').onclick = ()=>{ player.currentTime = Math.max(0,player.currentTime-15); };
$('#ahead15').onclick = ()=>{
  if (Number.isFinite(player.duration)) player.currentTime = Math.min(player.duration,player.currentTime+15);
};
$('#play-rate').onclick = ()=>{
  const rates = [1,1.15,1.25,1.5,1.75,2,.85];
  player.playbackRate = rates[(rates.indexOf(Number(player.playbackRate.toFixed(2)))+1)%rates.length];
};
player.onratechange = ()=>{ $('#play-rate').textContent = Number(player.playbackRate.toFixed(2))+'×'; };
player.ontimeupdate = ()=>{
  if (player.hidden || !currentDuet) return;
  const chapters = currentDuet.script.chapters || [];
  const active = chapters.findLastIndex(c=>currentDuet.script.turns[c.index].start <= player.currentTime+.01);
  $('#duet-chapters div').querySelectorAll('button').forEach((btn,i)=>{
    if (i===active && !btn.hasAttribute('aria-current')) btn.setAttribute('aria-current','true');
    else if (i!==active && btn.hasAttribute('aria-current')) btn.removeAttribute('aria-current');
  });
};
$('#load-example').onclick = ()=>{
  if (!mediaSpace || linkRequest) return;
  linkInput.value = 'https://changelog.com/podcast/622';
  linkInput.dispatchEvent(new Event('input'));
  linkInput.focus();
  linkInput.select();
};

function applyAudioConfig(next) {
  if (!settingsDialog) return;
  if (paperPermit && paperPermit.revision !== next.revision) {
    showProduction([]);
    paperPermit = null;
    paperPodcast.checked = false;
  }
  audioConfig = next;
  duetPanel.dataset.mode = next.revision ? 'dsh' : 'script';
  $('#voice-label').textContent = next.error || (next.revision ? '配音模型 · '+next.model : '未配置配音 · 可先生成对谈稿');
  $('#voice-open').textContent = next.revision ? '音频模型设置' : '配置音频模型';
  syncDuet();
}
