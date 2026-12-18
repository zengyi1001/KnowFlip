const $ = selector => document.querySelector(selector);
const icons = {
  learn:'M2 9l10-5 10 5-10 5L2 9Zm4 2v6q6 5 12 0v-6m4-2v7',
  wave:'M2 10v4m4-8v12m4-15v18m4-14v10m4-12v14m4-9v4',
  chip:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  settings:'M3 7h4m5 0h9M3 17h9m5 0h4M12 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M17 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  folder:'M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6Z',
  refresh:'M21 11a9 9 0 0 0-15-6L3 8m0-6v6h6m-6 5a9 9 0 0 0 15 6l3-3m0 6v-6h-6',
  link: 'M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l2-2',
  book: 'M12 6Q7 3 2 5V19Q7 17 12 20Q17 17 22 19V5Q17 3 12 6V20',
  shield: 'M12 2L21 6V11Q21 18 12 22Q3 18 3 11V6ZM8 12L11 15L16 9',
  up: 'M12 20V4M5 11L12 4L19 11',
  file: 'M5 2H14L20 8V22H5ZM14 2V8H20M9 12H16M9 16H16',
  close: 'M5 5L19 19M19 5L5 19',
  download: 'M12 3V15M7 10L12 15L17 10M3 15V20H21V15',
  phone: 'M7 2H17Q19 2 19 4V20Q19 22 17 22H7Q5 22 5 20V4Q5 2 7 2ZM11 18H13',
  minus: 'M5 12H19',
  plus: 'M5 12H19M12 5V19',
  expand: 'M4 9V4H9M15 4H20V9M20 15V20H15M9 20H4V15',
  shrink: 'M9 4V9H4M20 9H15V4M15 20V15H20M4 15H9V20',
  prev: 'M15 6L9 12L15 18',
  next: 'M9 6L15 12L9 18',
};
function drawIcon(node, name) {
  node.setAttribute('aria-hidden', 'true');
  node.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85"
    stroke-linecap="round" stroke-linejoin="round"><path d="${icons[name]}"/></svg>`;
}
document.querySelectorAll('[data-icon]').forEach(node => drawIcon(node, node.dataset.icon));
document.querySelectorAll('[data-dialog]').forEach(button => {
  button.onclick = () => document.getElementById(button.dataset.dialog).showModal();
});
document.querySelectorAll('.dismiss').forEach(button => {
  button.onclick = () => button.closest('dialog').close();
});

const mediaSpace = document.body.dataset.space === 'media';
const shell = mediaSpace && window.parent !== window ? window.parent.knowFlip : null;
const drop = $('#drop');
const options = $('#options');
const transcriptType = 'application/vnd.readpetal.transcript+json';
const isTranscript = source => source?.type === transcriptType;
const useModel = $('#use-model');
let modelKey;
function clearModel() {
  if (!modelKey) return;
  fetch('./api/model', {method:'DELETE', headers:{'X-PaperFlow-AI':modelKey}, keepalive:true}).catch(()=>{});
  modelKey = undefined;
}
function updateModelHint() {
  if (!useModel) return;
  $('#summary-hint').textContent = useModel.checked ? '在摘要前概览全文，在各章开头说明作者观点和依据' : '开启下方模型后，在摘要前和各章开头添加中文导读';
  $('#summary-label').textContent = isTranscript(file) ? '分节导读' : '全文与章节导读';
  if (isTranscript(file)) $('#summary-hint').textContent = '开启 DSH 模型后，在各节开头添加中文导读';
  $('#card-hint').textContent = useModel.checked ? '正面中文提问，背面用中文解释知识点并附出处' : '需开启下方模型，生成中文问答';
}
window.addEventListener('pagehide', clearModel);
// Only the PDF controls may authorize a study request or invalidate a layout.
function selectedStudyTools() {
  return $('#study').querySelectorAll('input[form="options"][name]:checked').length;
}
function updateStudyBadge() {
  const count = selectedStudyTools() + Number(!!$('#study-audio')?.checked);
  $('#enabled').hidden = !count;
  $('#enabled').textContent = count;
}
function modelRequested() {
  return useModel?.checked && selectedStudyTools() > 0;
}
const preview = $('#preview');
const download = $('#download');
const paper = $('#paper');
const loading = $('#loading');
const alertBox = $('#error');
let file = null;
let result = null;
let page = 1;
let zoom = 100;
let revision = 0;
let generating = false;
let imageRequest;
let edition = 'reading';
const names = {reading:'阅读版', concise:'精简版', flashcards:'闪卡'};
const buttons = document.querySelectorAll('[data-edition]');
const modes = document.querySelectorAll('.mode button[aria-controls]');
modes.forEach(button => {
  button.onclick = () => {
    for (const mode of modes) {
      mode.setAttribute('aria-pressed', mode === button);
      document.getElementById(mode.getAttribute('aria-controls')).hidden = mode !== button;
    }
  };
});

function selectEdition(name, start = null) {
  if (!result) return;
  endPractice();
  edition = name;
  $('#download-error').hidden = true;
  result.pages = result.editions[name];
  for (const button of buttons) {
    button.hidden = !result.editions[button.dataset.edition];
    button.setAttribute('aria-pressed', button.dataset.edition === name);
  }
  $('#editions').hidden = Object.keys(result.editions).length < 2;
  $('#action').textContent = '下载' + names[name] + ' PDF';
  let notes = isTranscript(file) ? ['文字稿 · 请对照原声核对'] : [];
  if (result.report?.options.vocabulary ?? options.elements.vocabulary.checked) notes.push(result.counts.vocabulary ? result.counts.vocabulary + ' 个生词' : '未匹配到词典中的生词');
  if (isTranscript(file) && name==='reading') $('#action').textContent='下载手机阅读版 PDF';
  if (!isTranscript(file) && !useModel && (result.report?.options.summaries ?? options.elements.summaries.checked)) notes.push(result.counts.summaries ? result.counts.summaries + ' 章要点' : '未识别到可摘录的正文');
  if (name === 'flashcards') {
    notes = ['共 ' + result.pages / 2 + ' 张闪卡，翻到下一页核对答案。'];
  } else if (name === 'concise') {
    const {removed, reduction, folded} = result.quality;
    notes.length = 0;
    notes.push(removed ? '删去 ' + removed + ' 个分句单元，正文字符减少 ' + reduction + '%。' : '没有删句。');
    if (folded) notes.push('另收起 ' + folded + ' 段证明。');
    if (result.quality.suggestions) notes.push('「目录与摘录」里另有 '+result.quality.suggestions+' 句可选。');
    else if (removed) notes.push('可在「目录与摘录」恢复原句。');
  }
  if (result.requires_model) notes.push(isTranscript(file) ? '开启 DSH 默认模型并重新生成，即可获取分节导读或知识闪卡。' : '开启「使用 DSH 默认模型」并重新生成，即可获取中文导读或知识闪卡。');
  const ai = result.model;
  const guides = $('#open-guides'), cards = $('#open-cards');
  const hasOverview = ai?.paper_guide === 'ready';
  guides.hidden = !ai?.summaries && !hasOverview;
  cards.hidden = !ai?.cards;
  $('#study-result').hidden = guides.hidden && cards.hidden;
  if (ai) {
    const parts = [];
    if (ai.terms) parts.push(ai.terms+' 条模型释义');
    if (hasOverview) parts.push('已生成全文导读');
    if (ai.paper_guide === 'missing') parts.push('全文导读未通过生成或出处检查，可重新生成');
    if (ai.paper_guide === 'insufficient') parts.push('全文导读缺少可用的摘要或正文依据');
    guides.textContent = !ai.summaries && hasOverview ? '查看全文导读' : '查看导读 · '+ai.summaries+'/'+ai.chapters+' 章';
    cards.textContent = '复习闪卡 · '+ai.cards+' 张';
    if (ai.requested?.includes('summaries') && !ai.summaries) parts.push('章节导读未生成');
    if (ai.requested?.includes('flashcards') && !ai.cards) parts.push('闪卡未生成');
    if (parts.length) notes.push(parts.join('、'));
    const problems = {
      expired:'学习材料缓存已过期，本次只重新排版。需要时请手动重新生成',
      timeout:'模型响应超时',length:'模型输出被截断',provider:'模型服务请求失败',
      empty:'模型未返回正文',format:'模型返回格式错误',changed:'默认模型已更换',
      unavailable:'未找到可用的 DSH 默认模型',budget:'已达到本次处理上限',
      validation:'部分内容未通过中文或出处检查，或模型未提供结果',no_text:'没有可核对的正文'
    };
    if (ai.partial) notes.push((ai.failures || []).map(k=>problems[k]).filter(Boolean).join('、') || '部分学习材料未生成');
  }
  $('#report').textContent = notes.join(name === 'reading' ? ' · ' : '');
  $('.sheet').hidden = true;
  $('.pager').hidden = true;
  display(start ?? result.positions?.[name] ?? 1);
}

buttons.forEach(button => {
  button.onclick = () => { showPlayer(false); selectEdition(button.dataset.edition); };
});

function showError(error) {
  alertBox.hidden = !error;
  alertBox.textContent = error || '';
  if (error) {
    if (preview.classList.contains('expanded')) expand(false);
    alertBox.focus();
  }
}

async function checked(response) {
  if (!response.ok) {
    const info = await response.json().catch(() => ({}));
    const error = new Error(info.error || '服务暂时不可用，请稍后重试。');
    error.status = response.status;
    if (Array.isArray(info.timeline)) error.timeline = info.timeline;
    throw error;
  }
  return response;
}

function release(id) {
  fetch('./api/document', { method: 'DELETE', headers: {'X-Document':id}, keepalive:true }).catch(() => {});
}

function fail(error) {
  if (paperPermit?.source) {
    showProduction([...timeline,productionEvent('source','未能读取论文','error')],!paperPermit.revision);
    paperPermit = null;
    paperPodcast.checked = false;
  }
  imageRequest?.abort();
  showError(error instanceof TypeError ? '无法连接工作台，请检查网络后重试。' : error.message);
  loading.hidden = true;
  $('#action').textContent = '重新生成';
  $('#output-actions').hidden = $('#study-result').hidden = true;
  download.disabled = false;
  $('.pager').hidden = true;
  $('.sheet').hidden = true;
  if (result) release(result.id);
  result = null;
  syncDuet();
  resetReader();
  $('#page-error').hidden = $('#download-error').hidden = true;
  $('#retry-page').onclick = null;
  $('#editions').hidden = true;
  $('#report').textContent = '';
}

async function display(index) {
  if (!result || index < 1 || index > result.pages) return;
  imageRequest?.abort();
  imageRequest = new AbortController();
  const { signal } = imageRequest;
  $('#page-error').hidden = true;
  $('#retry-page').onclick = null;
  loading.hidden = false;
  $('#loading span').textContent = '正在加载页面…';
  let url;
  try {
    const response = await checked(await fetch('./api/document/' + index + '?edition=' + edition, {
      headers: {'X-Document':result.id}, signal,
    }));
    url = URL.createObjectURL(await response.blob());
    const next = new Image();
    next.src = url;
    await next.decode();
    if (signal.aborted) return;
    URL.revokeObjectURL(paper.src);
    paper.src = url;
    paper.alt = file.name + '，' + names[edition] + '，第 ' + index + ' 页';
    url = undefined;
    page = index;
    result.positions[edition] = index;
    updateReader();
    $('#flip').hidden = edition !== 'flashcards';
    $('#flip').setAttribute('aria-label', page % 2 ? '查看答案' : '返回题面');
    $('#number').textContent = page + ' / ' + result.pages;
    $('#prev').disabled = page === 1;
    $('#next').disabled = page === result.pages;
    if (document.activeElement === $('#prev') && page === 1) $('#next').focus();
    if (document.activeElement === $('#next') && page === result.pages) $('#prev').focus();
    $('.scroller').scrollTo(0,0);
    $('.sheet').hidden = false;
    $(".pager").hidden = !!drill;
    loading.hidden = true;
  } catch (error) {
    if (signal.aborted) return;
    if (error.status === 404) return fail(error);
    // Retain the document, review queue and requested page on transient errors.
    loading.hidden = true;
    $('.sheet').hidden = $('.pager').hidden = true;
    $('#reader-bar').hidden = $('#drill').hidden = true;
    $('#page-error p').textContent = names[edition] + '第 ' + index + ' 页加载失败。请检查连接后重试。';
    $('#page-error').hidden = false;
    $('#retry-page').onclick = () => {
      $('.scroller').focus({preventScroll:true});
      display(index);
    };
    $('#retry-page').focus();
  } finally {
    if (url) URL.revokeObjectURL(url);
  }
}

async function convert(keep, omit=profile.omit, reflow=false) {
  const params = new URLSearchParams(new FormData(options));
  params.set('originals', Number(options.elements.originals.checked));
  const body = new FormData();
  body.append('document', file);
  const {depth, words, glossary} = profile;
  const settings = {depth, words, glossary};
  if (options.elements.concise?.checked) {
    Object.assign(settings, {compression:profile.compression, keep, omit, fold:profile.fold && options.elements.originals.checked});
  }
  body.append('profile', JSON.stringify(settings));
  const headers = {};
  if (modelRequested()) {
    modelKey ??= Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
    headers['X-PaperFlow-AI'] = modelKey;
    if (reflow) params.set('reflow','1');
  }
  const response = await checked(await fetch('./api/convert?' + params, {method:'POST', body, headers}));
  return response.json();
}

function acceptConversion(data, positions) {
  data.positions = Object.fromEntries(Object.entries(positions).filter(([key,n]) => data.editions[key] >= n));
  result = data;
  $('#output-actions').hidden = false;
  $('#regenerate').disabled = !data.restored;
  readReport(data).catch(error => readerError(data,error));
  download.disabled = false;
  selectEdition(data.editions[edition] ? edition : 'reading');
  data.tracking = trackOutput(data);
  syncDuet();
  startQueuedDuet();
  notifyReady();
}

let lastPositions = {};
// Coalesce changes while a previous layout is still being typeset.
let cacheOnly = false;
async function generate(newFile = false, restored = null, reflow = false) {
  cacheOnly = reflow;
  $('#output-actions').hidden = $('#study-result').hidden = $('#save-status').hidden = true;
  if (newFile) lastPositions = {};
  else if (result) lastPositions = result.positions;
  revision++;
  showError('');
  imageRequest?.abort();
  if (result) release(result.id);
  result = null;
  syncDuet();
  resetReader();
  $('#page-error').hidden = $('#download-error').hidden = true;
  $('#retry-page').onclick = null;
  $('#editions').hidden = true;
  $('#report').textContent = '';
  URL.revokeObjectURL(paper.src);
  paper.removeAttribute('src');
  $('.sheet').hidden = true;
  $('.pager').hidden = true;
  if (!file) {
    loading.hidden = true;
    return;
  }
  if (restored) {
    acceptConversion(restored, {});
    return;
  }
  loading.hidden = false;
  waitingForPaper();
  $('#loading span').textContent = modelRequested() && !reflow ? '正在用 DSH 模型生成学习材料…' : '正在生成预览…';
  $('#action').textContent = '正在排版…';
  download.disabled = true;
  if (generating) return;
  generating = true;
  try {
    while (file && !result) {
      const current = revision;
      try {
        const data = await convert(profile.keep,profile.omit,cacheOnly);
        if (current !== revision) {
          release(data.id);
          continue;
        }
        acceptConversion(data, lastPositions);
      } catch (error) {
        if (current === revision) throw error;
      }
    }
  } catch (error) {
    fail(error);
  } finally {
    generating = false;
  }
}
const linkForm = $('#link-import');
const linkInput = $('#paper-url');
let linkRequest;

function importing(controller) {
  linkRequest = controller;
  linkInput.readOnly = !!controller;
  $('#link-import button').textContent = controller ? '取消' : '导入';
  $('#link-progress').hidden = !controller;
  $('#link-help').hidden = !!controller;
  $('#episode').disabled = !!controller;
  if (controller) $('#link-progress').textContent = '正在导入公开内容…';
}

function clearLinkError() {
  if (linkInput.hasAttribute('aria-invalid')) {
    linkInput.removeAttribute('aria-invalid');
    linkInput.setAttribute('aria-describedby','link-help');
    showError('');
  }
}

const episode = $('#episode');
function resetEpisode() {
  episode.hidden = true;
  episode.replaceChildren();
}
linkInput.oninput = () => { clearLinkError(); resetEpisode(); };
episode.onchange = () => {
  clearLinkError();
  showError('');
};
window.addEventListener('pagehide', () => linkRequest?.abort());

async function resolveLink(url, signal) {
  const links = url.match(/https?:\/\/[^\s<>"'【】「」《》。，；！？、）]+/gi) || [];
  if (links.length > 1) throw new Error('检测到多个链接，请每次只导入一条。');
  if (links.length === 1) url = links[0].replace(/[.,;!)\]}]+$/,'');
  const paperLink = /^(?:https?:\/\/)?(?:www\.)?arxiv\.org\//i.test(url);
  if (paperLink === mediaSpace) {
    throw new Error(mediaSpace ? '请切换到「论文处理」导入 arXiv 链接。' : '请粘贴 arXiv 链接。播客或视频请切换到「音视频处理」。');
  }
  if (paperLink) url = url.split(/[?#]/,1)[0];
  // A media POST only starts the job. Obtain its handle even when cancellation
  // races the first response so the child can be stopped immediately.
  const response = await checked(await fetch(paperLink ? './api/import/arxiv' : './api/import/share', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(paperLink ? {url} : {url, episode:episode.value || null}), signal:paperLink ? signal : undefined,
  }));
  const name = response.headers.get('X-Paper-Name');
  if (name) return new File([await response.blob()],name,{type:'application/pdf'});
  const {job} = await response.json();
  if (!job) throw new Error('未能创建导入任务，请重试。');
  const headers = {'X-Document':job};
  const cancel = () => fetch('./api/import/job',{method:'DELETE', headers, keepalive:true}).catch(()=>{});
  if (signal.aborted) { cancel(); signal.throwIfAborted(); }
  signal.addEventListener('abort',cancel,{once:true});
  try {
    for (;;) {
      signal.throwIfAborted();
      const poll = await checked(await fetch('./api/import/job',{headers,signal}));
      const data = await poll.json();
      signal.throwIfAborted();
      if (poll.status === 202) {
        $('#link-progress').textContent = data.progress;
        await new Promise(resolve=>setTimeout(resolve,750));
        continue;
      }
      if (data.episodes) {
        resetEpisode();
        episode.add(new Option('选择要导入的单集…',''));
        for (const item of data.episodes) episode.add(new Option(item.title,item.id));
        episode.hidden = false;
        return null;
      }
      const title = data.title.replace(/[\\/:*?"<>|]/g,' ').trim().slice(0,90) || '文字稿';
      const source = new File([JSON.stringify(data)], title,{type:transcriptType});
      source.transcribed = data.origin === '本机转写';
      return source;
    }
  } finally {
    signal.removeEventListener('abort',cancel);
    if (!signal.aborted) cancel();
  }
}
linkForm.onsubmit = async event => {
  event.preventDefault();
  if (linkRequest) {
    linkRequest.abort();
    importing(null);
    linkInput.focus();
    return;
  }
  clearLinkError();
  showError('');
  const controller = new AbortController();
  importing(controller);
  try {
    const url = linkInput.value.trim();
    if (!url) throw new Error('请先粘贴一条链接或分享文案。');
    if (!episode.hidden && !episode.value) {
      importing(null);
      showError('请先选择一集。');
      episode.focus();
      return;
    }
    const source = await resolveLink(url,controller.signal);
    if (controller.signal.aborted) return;
    importing(null);
    if (source) choose(source);
    else episode.focus();
  } catch (error) {
    if (controller.signal.aborted) return;
    importing(null);
    linkInput.setAttribute('aria-invalid','true');
    linkInput.setAttribute('aria-describedby','error');
    showError(error instanceof TypeError ? '无法连接工作台，请稍后重试。' : error.message);
    linkInput.focus();
  }
};

function choose(selected, restored = null) {
  if (selected && isTranscript(selected)!==mediaSpace) {
    showError(mediaSpace ? '请在「论文处理」中导入 PDF。' : '请在「音视频处理」中导入节目。');
    return;
  }
  if (selected && !isTranscript(selected) && (!/\.pdf$/i.test(selected.name) || selected.size > 25 * 1024 * 1024)) {
    showError('请选择 25 MB 以内的 PDF 文件。');
    return;
  }
  linkRequest?.abort();
  importing(null);
  clearLinkError();
  linkInput.value = '';
  resetEpisode();
  linkForm.hidden = !!selected;
  clearModel();
  if ((file || isTranscript(selected)) && useModel) useModel.checked = false;
  if (file && !restored) window.applyWorkspaceDefaults?.();
  if (file) profile.glossary = "";
  profile.keep = [];
  profile.omit = [];
  file = selected;
  resetDuet(selected,restored?.project?.payload?.duet,!!restored);
  const media = isTranscript(file);
  for (const name of ['ocr','originals','vocabulary','flashcards','concise','summaries']) {
    const control = options.elements[name];
    if (!control) continue;
    const hide = media && (['ocr','originals','concise'].includes(name) || (!useModel && name!=='vocabulary'));
    control.closest('label').hidden = control.disabled = hide;
    if (hide && control.type === 'checkbox' && name !== 'originals') control.checked = false;
  }
  const tidy = options.elements.tidy;
  const canTidy = media && (restored ? restored.report?.media?.label?.includes('本机转写') : selected.transcribed);
  $('#tidy-choice').hidden = tidy.disabled = !canTidy;
  if (!restored) tidy.checked = !!canTidy;
  $('#media-hint').hidden = $('#media-study').hidden = !media;
  $('.settings').hidden = mediaSpace && !file;
  updateStudyBadge();
  updateModelHint();
  $('#selected').hidden = $('#remove').hidden = !file;
  $('#comparison').hidden = $('#intro-label').hidden = !!file;
  $('.canvas').hidden = $('.tools').hidden = download.hidden = !file;
  if (!file) {
    edition = 'reading';
    resize(100);
    $('#filename').textContent = $('#filesize').textContent = '';
  }
  drop.hidden = mediaSpace || !!file;
  if (file) {
    $('#filename').textContent = file.name;
    $('#filesize').textContent = media ? '音视频文字稿' : file.size < 10240 ? Math.ceil(file.size/1024)+' KB' : (file.size / 1024 / 1024).toLocaleString('zh-CN',{maximumFractionDigits:2}) + ' MB';
    $('#remove').focus({preventScroll:true});
  } else {
    (mediaSpace ? linkInput : drop).focus();
  }
  generate(true,restored);
}
drop.onclick = () => $('#file').click();
$('#file').onchange = event => {
  if (event.target.files.length) choose(event.target.files[0]);
  event.target.value = '';
};
window.ondragover = event => {
  event.preventDefault();
  drop.classList.add('drag');
};
window.ondragleave = () => drop.classList.remove('drag');
window.ondrop = event => {
  event.preventDefault();
  drop.classList.remove('drag');
  if (event.dataTransfer.files.length === 1) choose(event.dataTransfer.files[0]);
  else showError('每次请拖入一份 PDF。');
};
function newTask() {
  if (preview.classList.contains('expanded')) expand(false);
  for (const name of ['summaries','flashcards','concise']) {
    if (options.elements[name]) options.elements[name].checked = false;
  }
  $('[aria-controls="layout"]')?.click();
  choose(null);
  window.scrollTo(0,0);
}
$('#remove').onclick = async () => {
  const source = file, output = result;
  // Let the project library finish copying the PDFs before releasing the session.
  await output?.tracking;
  if (!source || file !== source || output !== result) return;
  const unsaved = output && !output.project?.saved && !recent.has(output.project?.info.id);
  if (!duetRequest && !generating && !unsaved) return newTask();
  $('#new-detail').textContent = [
    generating ? '当前排版尚未完成，新建后将放弃这次结果。' : '',
    duetRequest ? '正在生成播客，新建后将取消生成并清除本次播客进度。' : '',
    unsaved ? '当前结果未能暂存，建议先下载或保存项目。' : '',
  ].filter(Boolean).join('');
  $('#new-confirm').onclick = () => {
    $('#new-task').close();
    if (file === source) newTask();
  };
  $('#new-task').showModal();
};
$('.settings').onchange = event => {
  const choice = event.target;
  if (choice.form !== options) return;
  updateStudyBadge();
  if (choice.closest('#study') || (choice.name === 'tidy' && modelRequested())) {
    updateModelHint();
    if (modelKey && (!modelRequested() || (generating && !choice.checked))) clearModel();
    if (file && result) {
      $('#regenerate').disabled = true;
      $('#pending').hidden = false;
      download.disabled = true;
      return;
    }
    if (file) edition = choice.checked && choice.name in names ? choice.name : 'reading';
  }
  $('#trace').textContent = options.elements.originals.checked
    ? '点击阅读版页脚可跳转至原页' : '仅在页脚标注原文页码';
  if (file && $('#pending').hidden) {
    generate(false,null,['size','spacing','originals'].includes(choice.name));
  }
};
download.onclick = async () => {
  if (!result) return generate();
  const current = revision;
  const id = result.id;
  const selected = edition;
  $('#download-error').hidden = true;
  download.disabled = true;
  try {
    const response = await checked(await fetch('./api/document?edition=' + selected, {headers:{'X-Document':id}}));
    const blob = await response.blob();
    if (current !== revision) return;
    savePdf(blob,file.name,selected);
  } catch (error) {
    if (current !== revision) return;
    if (error.status === 404) return fail(error);
    if (edition !== selected) return;
    $('#download-error').textContent = names[selected] + '下载失败。请检查连接后重新下载。';
    $('#download-error').hidden = false;
  } finally {
    if (current === revision) download.disabled = !$("#pending").hidden;
  }
};
function resize(value) {
  zoom = Math.max(60, Math.min(200, value));
  $('.sheet').style.setProperty('--zoom',zoom / 100);
  $('#reset').textContent = zoom + '%';
  $('#minus').disabled = zoom === 60;
  $('#plus').disabled = zoom === 200;
}
$('#flip').onclick = () => display(page % 2 ? page + 1 : page - 1);
$('#prev').onclick = () => display(page-1);
$('#next').onclick = () => display(page+1);
$('#minus').onclick = () => resize(zoom-20);
$('#plus').onclick = () => resize(zoom+20);
$('#reset').onclick = () => resize(100);
function expand(active) {
  preview.classList.toggle('expanded',active);
  $('header').inert = $('aside').inert = $('.skip').inert = active;
  $('#expand').setAttribute('aria-pressed',active);
  $('#expand').title = active ? '退出展开预览' : '展开预览';
  $('#expand').setAttribute('aria-label',$('#expand').title);
  drawIcon($('#expand span'),active ? 'shrink' : 'expand');
  $('#expand').focus();
}
$('#expand').onclick = () => expand(!preview.classList.contains('expanded'));
preview.onkeydown = event => {
  if (!$('#page-error').hidden) {
    if (event.key === 'Escape' && preview.classList.contains('expanded')) expand(false);
    return;
  }
  if (practiceKeys(event)) return;
  if (event.key === 'Escape') expand(false);
  if (event.key === 'ArrowRight' && loading.hidden) display(page+1);
  if (event.key === 'ArrowLeft' && loading.hidden) display(page-1);
};
