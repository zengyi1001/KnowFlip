// The audio belongs to the source, independently of PDF layout and study options.
const duetPanel = $('#duet');
const player = $('#duet-player');
const duetRun = $('#duet-run');
const duetStatus = $('#duet-progress');
let currentDuet = null;
let duetRequest;
let pendingEdits;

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
  duetRun.textContent = clip ? '重新编稿并配音' : '生成中文对谈';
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
    contents.open = false;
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
    player.src = URL.createObjectURL(clip.audio);
  }
  player.load();
}

function resetDuet(source, saved) {
  duetRequest?.abort();
  duetRequest = null;
  duetStatus.textContent = '';
  $('#duet-consent').close();
  $('#duet-notes').close();
  $('#duet-turns').replaceChildren();
  displayDuet(saved || null);
  duetRun.hidden = !duetPanel.dataset.mode;
  duetPanel.hidden = !isTranscript(source);
}

function duetTime(seconds) {
  return Math.floor(seconds/60) + ':' + String(Math.floor(seconds%60)).padStart(2,'0');
}

$('#duet-download').onclick = () => downloadDuet(currentDuet);
$('#duet-text').onclick = () => {
  const {turns,evidence,credit} = currentDuet.script;
  const list = $('#duet-turns');
  list.replaceChildren();
  $('#duet-edit-actions').hidden = !!duetRequest || !duetPanel.dataset.mode;
  $('#duet-edit').textContent = '修改台词';
  $('#duet-revoice').hidden = true;
  const headings = new Map((currentDuet.script.chapters || []).map(c=>[c.index,c.title]));
  for (const [index,turn] of turns.entries()) {
    if (headings.has(index)) list.append(el('h3',headings.get(index)));
    const item = el('article');
    const play = action(duetTime(turn.start) + ' · ' + turn.speaker + '声', () => playTurn(turn));
    const source = el('details');
    source.append(el('summary','原节目文字稿'));
    for (const id of turn.sources) {
      const row = evidence[id];
      const quote = el('p',row.text);
      quote.lang = currentDuet.script.source_language || 'en';
      source.append(el('small','原节目片段 · ' + duetTime(row.time)),quote);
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
  if (!isTranscript(file) || duetRequest) return;
  const source = file;
  const controller = new AbortController();
  const {signal} = controller;
  duetRequest = controller;
  const key = !draft && duetPanel.dataset.mode === 'dsh'
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b=>b.toString(16).padStart(2,'0')).join('') : null;
  const headers = {'Content-Type':'application/json','X-Document':'duet'};
  if (key) headers['X-PaperFlow-AI'] = key;
  duetRun.textContent = '取消生成';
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
    const body = draft ? JSON.stringify({...JSON.parse(await source.text()),draft}) : source;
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
      const audio = new Blob([Uint8Array.from(atob(data.mp3),c=>c.charCodeAt(0))],{type:'audio/mpeg'});
      $('#duet-notes').close();
      displayDuet({audio,script:data.script});
      // Never mutate a previously saved version or one that is being saved.
      const previous = result?.project;
      if (previous) {
        const info = {...previous.info,id:crypto.randomUUID(),created:Date.now(),
          bytes:previous.info.bytes-(previous.payload.duet?.audio.size || 0)};
        const record = {info,payload:{...previous.payload}};
        includeDuet(record,currentDuet);
        result.project = record;
        remember(record);
        updateSave();
        saveStatus('');
        if (projectsDialog.open) listProjects();
      }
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
      duetRun.textContent = currentDuet ? '重新编稿并配音' : '生成中文对谈';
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
