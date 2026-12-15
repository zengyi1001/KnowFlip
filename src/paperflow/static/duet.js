// The audio belongs to the source, independently of PDF layout and study options.
const duetPanel = $('#duet');
const player = $('#duet-player');
const duetRun = $('#duet-run');
const duetStatus = $('#duet-progress');
let currentDuet = null;
let duetRequest;
let pendingEdits;
let retryDraft;
if (!mediaSpace) {
  $('#download-error').after(duetPanel);
  $('#study-audio').onclick = () => {
    $('#voice-settings').open = true;
    duetPanel.scrollIntoView({block:'nearest'});
    duetRun.focus({preventScroll:true});
  };
}
$('#duet-retry').onclick = ()=>createDuet(retryDraft);


function includeDuet(record, clip) {
  record.payload.duet = clip;
  record.info.duet = true;
  record.info.bytes += clip.audio.size;
}

function downloadDuet(clip) {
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
  $('#audio-kind').textContent = clip?.demo ? '示例节目 · 合成声音' : clip ? '中文对谈 · 合成声音' : '';
  $('#audio-intro').hidden = !!clip;
  $('#duet-download').hidden = !!clip?.demo;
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
    contents.hidden = chapters.length === 0;
    contents.open = true;
    const links = contents.querySelector('div');
    links.replaceChildren();
    contents.querySelector('summary').textContent = '话题目录 · ' + chapters.length + ' 节';
    for (const [i,{index,title}] of chapters.entries()) {
      const turn = clip.script.turns[index];
      const button = action('',()=>playTurn(turn));
      button.append(el('span',duetTime(turn.start)),el('span',title + (!reviewAll && flagged.includes(i+1) ? ' · 待核对' : '')));
      links.append(button);
    }
  }
  if (clip) {
    $('#duet-title').textContent = clip.script.title;
    player.src = clip.demo ? './api/example/mp3' : URL.createObjectURL(clip.audio);
  }
  player.load();
}

function resetDuet(source, saved) {
  duetRequest?.abort();
  duetRequest = null;
  duetStatus.textContent = '';
  retryDraft = null;
  $('#duet-consent').close();
  $('#duet-notes').close();
  $('#duet-turns').replaceChildren();
  displayDuet(saved || null);
  duetPanel.hidden = !mediaSpace && !source;
  $('#transcript-download').hidden = !isTranscript(source);
  showPlayer(!!saved || (mediaSpace && !source));
}

function duetTime(seconds) {
  return Math.floor(seconds/60) + ':' + String(Math.floor(seconds%60)).padStart(2,'0');
}

$('#duet-download').onclick = () => downloadDuet(currentDuet);
$('#duet-text').onclick = () => {
  const {turns,evidence,credit} = currentDuet.script;
  const list = $('#duet-turns');
  list.replaceChildren();
  $('#duet-edit-actions').hidden = currentDuet.demo || !!duetRequest || !duetPanel.dataset.mode;
  $('#duet-edit').textContent = '修改台词';
  $('#duet-revoice').hidden = true;
  const headings = new Map((currentDuet.script.chapters || []).map(c=>[c.index,c.title]));
  for (const [index,turn] of turns.entries()) {
    if (headings.has(index)) list.append(el('h3',headings.get(index)));
    const item = el('article');
    const play = action(duetTime(turn.start) + ' · ' + turn.speaker + '声', () => playTurn(turn));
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
  list.append(el('small',credit));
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
    row.querySelector('button').disabled = editing;
    if (!editing) return row.querySelector('textarea').remove();
    const input = el('textarea');
    input.value = pendingEdits?.turns[i].text ?? text.textContent;
    input.maxLength = 86;
    input.rows = 3;
    input.setAttribute('aria-label','第 ' + (i+1) + ' 句台词');
    text.after(input);
  });
  if (editing) rows[0].querySelector('textarea').focus();
};
$('#duet-revoice').onclick = () => {
  const {title, turns, full, chapters, review_sections} = currentDuet.script;
  const inputs = document.querySelectorAll('#duet-turns textarea');
  const draft = {title, full, chapters, review_sections, turns:turns.map((t,i)=>({sources:t.sources,text:inputs[i].value.trim()}))};
  $('#duet-notes').close();
  pendingEdits = draft;
  createDuet(draft);
};

async function createDuet(draft=null) {
  if (!file || (!mediaSpace && !result?.paper) || duetRequest) return;
  const material = result?.paper;
  const style = draft?.style || (draft && currentDuet?.script.style) || $('#duet [name=style]:checked').value;
  const speed = $('#duet [name=speed]:checked').value;
  const source = file;
  const controller = new AbortController();
  const {signal} = controller;
  duetRequest = controller;
  const key = !draft && duetPanel.dataset.mode === 'dsh'
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('') : null;
  const headers = {'Content-Type':'application/json','X-Document':'duet'};
  if (key) headers['X-PaperFlow-AI'] = key;
  syncDuet();
  duetStatus.textContent = '准备节目原稿…';
  let job, grantReleased = false;
  const stop = () => {
    if (job) fetch('./api/import/job',{method:'DELETE',headers:{'X-Document':job},keepalive:true}).catch(()=>{});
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
    const body = JSON.stringify({...input,style,speed,draft:revision});
    signal.throwIfAborted();
    const start = await checked(await fetch('./api/duet',{method:'POST',headers,body}));
    ({job} = await start.json());
    if (!job) throw new Error('任务未能启动，请重试。');
    for (;;) {
      signal.throwIfAborted();
      const response = await checked(await fetch('./api/import/job',{headers:{'X-Document':job},signal}));
      const data = await response.json();
      signal.throwIfAborted();
      if (response.status===202) {
        duetStatus.textContent = data.progress;
        await new Promise(resolve=>setTimeout(resolve,850));
        continue;
      }
      if (data.error && data.script) {
        retryDraft = data.script;
        throw new Error(data.error);
      }
      retryDraft = null;
      const audio = new Blob([Uint8Array.from(atob(data.mp3),c=>c.charCodeAt(0))],{type:'audio/mpeg'});
      $('#duet-notes').close();
      displayDuet({audio,script:data.script});
      showPlayer(true);
      // Never mutate a previously saved version or one that is being saved.
      const previous = result?.project;
      if (previous) {
        const info = {...previous.info,id:crypto.randomUUID(),created:Date.now(),
          bytes:previous.info.bytes-(previous.payload.duet?.audio.size || 0)};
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
      duetStatus.textContent = '对谈已生成 · ' + duetTime(data.script.duration) + '。' +
        (previous ? '保存项目可保留音频。' : '请下载 MP3 保留音频。');
      break;
    }
  } catch (err) {
    if (!signal.aborted) duetStatus.textContent = err instanceof TypeError ? '工作台连接中断，请重试。' : err.message;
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
  } else if (duetPanel.dataset.mode==='dsh') $('#duet-consent').showModal();
  else createDuet();
};
$('#duet-allow').onclick = () => {
  $('#duet-consent').close();
  createDuet();
};
window.addEventListener('pagehide',()=>duetRequest?.abort());

function syncDuet() {
  const configured = !!duetPanel.dataset.mode;
  const busy = !!duetRequest;
  const clip = currentDuet?.demo ? null : currentDuet;
  const hasSource = !!file && (mediaSpace || !!result?.paper);
  $('#study-audio').hidden = mediaSpace || !hasSource || !configured;
  $('#duet-retry').hidden = !retryDraft || busy || !hasSource;
  $('#voice-settings').hidden = !configured;
  duetRun.hidden = !configured;
  duetRun.disabled = !busy && !hasSource;
  duetRun.textContent = busy ? '取消生成' : clip ? '重新编稿并配音' : mediaSpace ? '生成中文播客' : '生成解读播客';
  if (result?.restored && !mediaSpace && !result.paper && !busy) {
    duetStatus.textContent = '旧项目需先重新生成阅读版，才能提取论文原文。';
  }
  for (const field of duetPanel.querySelectorAll('fieldset')) {
    field.hidden = !configured;
    field.disabled = busy;
  }
  const selectedLabels = [...duetPanel.querySelectorAll('input:checked')].map(input=>input.nextElementSibling.textContent);
  $('#voice-settings summary').textContent = selectedLabels.join(' · ');
  const pace = $('#duet [name=speed]:checked').value;
  const style = $('#duet [name=style]:checked').value;
  const reuse = clip && pace !== (clip.script.speed || 'normal') && style === (clip.script.style || 'professional');
  $('#duet-retime').hidden = !configured || busy || !hasSource || !reuse;
  if (reuse && !busy) duetRun.hidden = true;
  $('#listen').hidden = !clip;
  $('#read').hidden = !file;
}
duetPanel.onchange = syncDuet;
$('#duet-retime').onclick = () => {
  createDuet(currentDuet.script);
};

function showPlayer(on) {
  if (!on) player.pause();
  if (on && preview.classList.contains('expanded')) expand(false);
  preview.hidden = on;
  $('#listen-panel').hidden = !on;
  if (on && currentDuet && !currentDuet.demo) $('#voice-settings').open = true;
  $('.go').href = on ? '#listen-panel' : '#preview';
  $('.go').textContent = on ? '前往播客试听' : mediaSpace ? '查看文字稿' : '查看阅读预览';
}
$('#read').onclick = () => {
  showPlayer(false);
  if (mediaSpace && edition!=='reading') selectEdition('reading');
  $('#listen').focus();
};
$('#listen').onclick = () => {
  showPlayer(true);
  player.focus();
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
