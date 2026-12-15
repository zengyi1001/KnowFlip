// Reading position, edits and the practice queue belong to this document only.
const profile = {fold:false,depth:'standard', compression:'safe', words:'auto', glossary:'', keep:[], omit:[]};
const library = $('#library');
const preferences = $('#preferences');
let previous = null;
let drill = null;
let section = 'outline';
let restoreIds = new Set();
const omitKeys = new Set();
let reviewing = false;

function el(tag, text = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}
function action(label, fn) {
  const button = el('button',label);
  button.type = 'button';
  button.onclick = fn;
  return button;
}
function readerError(data,error) {
  if (data !== result) return;
  $('#reader-error').hidden = false;
  $('#reader-error').textContent = error.message;
}
function readReport(data) {
  if (!data.request) {
    data.request = (async () => {
      const response = await checked(await fetch('./api/quality', {headers:{'X-Document':data.id}}));
      const report = await response.json();
      if (result === data) {
        data.report = report;
        if (loading.hidden && !$('.sheet').hidden) updateReader();
      }
      return report;
    })().catch(error => {data.request = null; throw error;});
  }
  return data.request;
}

function resetReader() {
  detail.close();
  clearDetail();
  endPractice();
  previous = null;
  restoreIds.clear();
  $('#reader-bar').hidden = $('#reader-error').hidden = $('#pending').hidden = true;
  $('#source-links').replaceChildren();
  $('#library-list').replaceChildren();
  library.close();
}

function jump(name,index,record=true) {
  if (!result || !index || !result.editions[name]) return;
  showPlayer(false);
  if (record) previous = {edition,page};
  library.close();
  selectEdition(name,index);
  $('.scroller').focus({preventScroll:true});
  preview.scrollIntoView({block:'nearest'});
}

// Shared zoom controls for the bundled example pages and checked PDF crops.
const detail = $('#detail');
const detailImage = $('#detail-image');
const detailScroll = $('#detail-scroll');
const cropLabels = {formula:'公式', figure:'图表', encoding_crop:'原文片段', paragraph:'原文段落'};
let detailRequest;
let detailIndex = 0;
let detailScale = 100;

function clearDetail() {
  detailRequest?.abort();
  detailImage.hidden = true;
  if (detailImage.src.startsWith('blob:')) URL.revokeObjectURL(detailImage.src);
  detailImage.removeAttribute('src');
}
detail.onclose = () => { if (!detail.open) clearDetail(); };

function setDetailScale(value, reset=false) {
  const ratio = detailScale;
  const x = detailScroll.scrollLeft + detailScroll.clientWidth / 2;
  const y = detailScroll.scrollTop + detailScroll.clientHeight / 2;
  detailScale = Math.max(100,Math.min(400,value));
  detail.style.setProperty('--magnify',detailScale/100);
  $('#detail-fit').textContent = detailScale+'%';
  $('#detail-minus').disabled = detailScale === 100;
  $('#detail-plus').disabled = detailScale === 400;
  if (document.activeElement.matches('#detail-minus:disabled,#detail-plus:disabled')) $('#detail-fit').focus();
  // Keep the inspected point in view when zooming an already enlarged crop.
  detailScroll.scrollTo(reset ? 0 : x*detailScale/ratio-detailScroll.clientWidth/2,
    reset ? 0 : y*detailScale/ratio-detailScroll.clientHeight/2);
}

function showDetail(width, height) {
  detailImage.width = width;
  detailImage.height = height;
  detail.style.setProperty('--native',width+'px');
  detail.style.setProperty('--aspect',height/width);
  if (!detail.open) detail.showModal();
  setDetailScale(100,true);
  detailScroll.focus({preventScroll:true});
}

document.querySelectorAll('#comparison figure button').forEach(button => {
  button.onclick = event => {
    const image = button.querySelector('img');
    if (!image.naturalWidth) return;
    const bounds = image.getBoundingClientRect();
    clearDetail();
    $('#detail-heading').textContent = button.closest('figure').querySelector('figcaption').textContent;
    $('#detail-origin').textContent = '排版示例';
    $('#detail-nav').hidden = $('#detail-compare').hidden = $('#detail-notice').hidden = true;
    detailImage.src = image.currentSrc;
    detailImage.alt = image.alt;
    detailImage.hidden = false;
    showDetail(image.naturalWidth,image.naturalHeight);
    // Keep a tapped figure or equation in view. Keyboard activation starts at the top.
    if (event.detail) {
      const fraction = (event.clientY - bounds.top) / bounds.height;
      detailScroll.scrollTop = detailImage.height * fraction - detailScroll.clientHeight / 2;
    }
  };
});

async function openDetail(index) {
  const data = result;
  if (!data?.report || !loading.hidden) return;
  const meta = data.report.outputs[edition];
  const rows = meta.crop_areas?.[page];
  const crop = rows?.[index];
  if (!crop) return;
  clearDetail();
  detailIndex = index;
  const label = cropLabels[crop.kind] || '原文片段';
  const lower = meta.continuations?.[page];
  const source = lower && crop.box[1] >= lower.y ? lower.page : meta.origins[page-1];
  $('#detail-heading').textContent = label;
  $('#detail-origin').textContent = '原文第 '+source+' 页';
  $('#detail-nav').hidden = rows.length < 2;
  $('#detail-count').textContent = (index+1)+' / '+rows.length;
  $('#detail-prev').disabled = index === 0;
  $('#detail-next').disabled = index === rows.length-1;
  $('#detail-compare').hidden = !meta.appendix;
  $('#detail-compare').onclick = () => {detail.close(); original(source);};
  $('#detail-retry').hidden = true;
  $('#detail-notice').hidden = false;
  $('#detail-status').textContent = '正在加载'+label+'…';
  detailImage.alt = '原文第 '+source+' 页，当前阅读页第 '+(index+1)+' 处'+label;
  showDetail(...crop.pixels);
  detailRequest = new AbortController();
  const {signal} = detailRequest;
  let url;
  try {
    const response = await checked(await fetch('./api/document/'+page+'?edition='+edition+'&crop='+(index+1)+(data.restored ? '&digest='+crop.digest : ''),
      {headers:{'X-Document':data.id},signal}));
    url = URL.createObjectURL(await response.blob());
    const image = new Image();
    image.src = url;
    await image.decode();
    if (signal.aborted || data !== result || !detail.open) return;
    if (image.naturalWidth !== crop.pixels[0] || image.naturalHeight !== crop.pixels[1]) {
      throw new Error('图像尺寸与本页不符，请更新工作台服务后重新生成。');
    }
    detailImage.src = url;
    url = undefined;
    detailImage.hidden = false;
    $('#detail-notice').hidden = true;
  } catch (error) {
    if (signal.aborted || data !== result || !detail.open) return;
    $('#detail-status').textContent = error instanceof TypeError ? '图像加载失败，请检查连接。' : error.message;
    $('#detail-retry').hidden = false;
  } finally {
    if (url) URL.revokeObjectURL(url);
  }
}
$('#detail-retry').onclick = () => openDetail(detailIndex);
$('#detail-prev').onclick = () => openDetail(detailIndex-1);
$('#detail-next').onclick = () => openDetail(detailIndex+1);
$('#detail-plus').onclick = () => setDetailScale(detailScale+50);
$('#detail-minus').onclick = () => setDetailScale(detailScale-50);
$('#detail-fit').onclick = () => setDetailScale(100,true);
$('#magnify').onclick = () => openDetail(0);
detail.onkeydown = event => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key === '+' || event.key === '=') setDetailScale(detailScale+50);
  else if (event.key === '-') setDetailScale(detailScale-50);
  else if (event.key === '0') setDetailScale(100,true);
  else return;
  event.preventDefault();
};

function firstReadingPage(meta, source) {
  return meta.origins.findIndex((upper,i) =>
    upper === source || meta.continuations?.[i+1]?.page === source) + 1;
}
function sourcePage() {
  const meta = result.report.outputs[edition];
  return meta.origins[page-1] || result.report.study.deck?.[Math.floor((page-1)/2)]?.page;
}
function original(index, fallback) {
  const name = edition === 'flashcards' ? 'reading' : edition;
  const meta = result.report.outputs[name];
  if (meta.appendix) jump(name, meta.pages - meta.appendix + index);
  else jump('reading', fallback || firstReadingPage(result.report.outputs.reading,index));
}
$('#compare').onclick = () => {
  const meta = result.report.outputs[edition];
  const detail = meta.detail_pages?.[page];
  if (detail) jump(edition,detail[0].body);
  else if (edition !== 'flashcards' && page > meta.pages - meta.appendix) {
    jump(edition,firstReadingPage(meta,page - (meta.pages - meta.appendix)));
  } else original(sourcePage());
};
$('#back-jump').onclick = () => {
  const dest = previous;
  previous = null;
  jump(dest.edition,dest.page,false);
};
function updateReader() {
  const meta = result.report?.outputs[edition];
  const links = $('#source-links');
  links.replaceChildren();
  $('#reader-bar').hidden = !!drill;
  $('#back-jump').hidden = !previous;
  $('#practice').hidden = edition !== 'flashcards';
  const crops = meta?.crop_areas?.[page] || [];
  $('#magnify').hidden = !crops.length;
  crops.forEach(({kind,box},index) => {
    const btn = action('',()=>openDetail(index));
    const [x,y,right,bottom] = box;
    btn.title = '放大第 '+(index+1)+' 处'+(cropLabels[kind] || '原文片段');
    btn.setAttribute('aria-label',btn.title);
    btn.setAttribute('aria-haspopup','dialog');
    btn.className = 'crop-link';
    btn.style.left = x/320*100+'%';
    btn.style.width = (right-x)/320*100+'%';
    btn.style.top = y/528*100+'%';
    btn.style.height = (bottom-y)/528*100+'%';
    links.append(btn);
  });
  $('#compare').hidden = !result.report?.outputs.reading.appendix;
  $('#compare-lower').hidden = true;
  $('#reader-error').hidden = true;
  if (meta) {
    for (const [y,url,time] of meta.timestamps?.[page] || []) {
      if (!url.startsWith('https://')) continue;
      const link = el('a');
      link.href = url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.setAttribute('aria-label',time+' 打开原始单集');
      link.style.top = (y-14)/528*100+'%';
      link.style.height = 21/528*100+'%';
      links.append(link);
    }
    const offset = meta.pages - meta.appendix;
    const appendix = edition !== 'flashcards' && page > offset;
    const sheet = meta.detail_pages?.[page];
    $('#compare').textContent = appendix || sheet ? '返回正文' : '对照原页';
    if (sheet) $('#compare').hidden = false;
    if (appendix && !firstReadingPage(meta,page-offset)) $('#compare').hidden = true;
    const target = Object.values(meta.detail_pages || {}).find(group => group[0].body === page);
    if (target || sheet) {
      const btn = action('',()=>jump(edition, sheet ? sheet[0].body : target[0].page));
      btn.title = sheet ? '返回正文第 '+sheet[0].body+' 页' : '查看 PDF 放大页';
      btn.setAttribute('aria-label',btn.title);
      btn.style.left = sheet ? '51.25%' : '70%';
      btn.style.width = sheet ? '48.75%' : '30%';
      btn.style.top = '0';
      btn.style.height = sheet ? '7.2%' : '6.44%';
      links.append(btn);
    }
    const lower = meta.continuations?.[page];
    if (meta.appendix && lower) {
      $('#compare').textContent = '上段原文 '+sourcePage();
      $('#compare-lower').textContent = '下段原文 '+lower.page;
      $('#compare-lower').hidden = false;
      $('#compare-lower').onclick = () => original(lower.page);
      for (const [i,source] of [sourcePage(),lower.page].entries()) {
        const btn = action('',()=>original(source));
        btn.setAttribute('aria-label','对照'+(i ? '下段' : '上段')+'原文第 '+source+' 页');
        btn.style.left = i*35+'%';
        btn.style.width = 110/320*100+'%';
        btn.style.bottom = '0';
        btn.style.height = 34/528*100+'%';
        links.append(btn);
      }
    }
    function pageAction(label, top, bottom, navigate) {
      const btn = action('',navigate);
      btn.title = label;
      btn.setAttribute('aria-label',btn.title);
      btn.style.top = top/528*100+'%';
      btn.style.height = (bottom-top)/528*100+'%';
      links.append(btn);
    }
    for (const [origin,top,bottom] of meta.citation_areas?.[page] || []) {
      pageAction('核对原文第 ' + origin + ' 页', top, bottom, ()=>original(origin));
    }
    for (const [target,top,bottom,title] of meta.contents_areas?.[page] || []) {
      pageAction('跳转到「' + title + '」第 ' + target + ' 页', top, bottom, ()=>jump(edition,target));
    }
  }
  if (drill) updateDrill();
}
$('#apply').onclick = () => {
  showPlayer(false);
  if (!options.elements[edition]?.checked) edition = 'reading';
  if (options.elements.flashcards.checked && !result?.editions.flashcards) edition = 'flashcards';
  else if (options.elements.concise?.checked && !result?.editions.concise) edition = 'concise';
  generate();
};

async function openLibrary(go=false, preferred=null) {
  if (!result || (go && !loading.hidden)) return;
  const data = result;
  try {
    const report = await readReport(data);
    if (data !== result) return;
    const choices = {outline:true, summaries:report.options.summaries,terms:report.options.vocabulary,
      cuts:report.options.concise,cards:!!data.editions.flashcards};
    for (const btn of $('#sections').children) btn.hidden = !choices[btn.dataset.section];
    $('#target-page').max = result.pages;
    $('#target-page').value = page;
    $('#page-total').textContent = '/ ' + result.pages + ' 页';
    $('#page-label').textContent = names[edition] + '第';
    restoreIds.clear();
    omitKeys.clear();
    reviewing=!!report.study.suggestions?.length && !report.study.removed.length;
    resetRestore();
    selectSection(go ? 'outline' : preferred && choices[preferred] ? preferred : edition==='flashcards' ? 'cards' : edition==='concise' ? 'cuts' :
      choices.summaries ? 'summaries' : choices.terms ? 'terms' : 'outline');
    library.showModal();
    if (go) $('#target-page').select();
  } catch (error) {readerError(data,error);}
}
$('#number').onclick = ()=>openLibrary(true);
$('#browse').onclick = ()=>openLibrary();
$('#goto').onsubmit = event => {
  event.preventDefault();
  jump(edition,Number($('#target-page').value));
};
function selectSection(value) {
  section = value;
  $('#restore-status').hidden = true;
  for (const btn of $('#sections').children) btn.setAttribute('aria-pressed',btn.dataset.section===value);
  $('#query').value = '';
  showRows();
}
for (const btn of $('#sections').children) btn.onclick=()=>selectSection(btn.dataset.section);
$('#query').oninput=()=>showRows();

function cardSources(study) {
  const sources = new Map(study.evidence.filter(e=>['flashcard','card_support'].includes(e.kind)).map(e=>[e.id,e]));
  return card => card.source_ids.map(id=>sources.get(id));
}

function showRows(limit=50) {
  const report=result.report;
  const {study,outputs}=report;
  const filter=$('#query').value.trim().toLowerCase();
  const list=$('#library-list');
  const entries=[];
  const include=(label,render) => {if(label.toLowerCase().includes(filter)) entries.push(render);};
  const cite = row => row.time ? action(row.time+' · 查看文字稿',()=>jump('reading',row.reading_page)) : action((outputs.reading.appendix?'原文 ':'对应正文 · 原页 ') + row.page + ' 页',()=>original(row.page,row.reading_page));
  const suggestions=study.suggestions || [];
  const choosing=section==='cuts' && reviewing && suggestions.length>0;
  if ($('#restore')) $('#restore').hidden=section!=='cuts' || (!study.removed.length && !suggestions.length);
  $('#download-list').hidden=!['terms','cards'].includes(section);
  $('#download-list').textContent=section==='terms'?'导出词表 TSV':'导出 Anki TSV';
  if (section==='outline') {
    const outline=outputs[edition].outline;
    const rows=outline.length ? outline : study.chapters.map(c=>({title:c.title,level:1,page:c.reading_page}));
    for (const item of rows) include(item.title,()=>{
      const row=action(item.title,()=>jump(edition,item.page));
      row.className='outline-row';
      row.style.paddingLeft=Math.min(4,(item.level-1))*14+'px';
      row.append(el('small','第 '+ item.page +' 页'));
      return row;
    });
  } else if (section==='summaries') {
    const evidence=new Map(study.evidence.filter(e=>e.kind==='summary').map(e=>[e.id,e]));
    const entries = study.paper_guide ? [study.paper_guide, ...study.chapters] : study.chapters;
    for (const c of entries) {
      const quotes=c.summary_ids.map(id=>evidence.get(id)).filter(Boolean);
      include(c.title+' '+(c.ai_summary || '')+' '+quotes.map(q=>q.text).join(' '),()=>{
        const row=el('article');
        row.append(action(c.title,()=>jump('reading',c.reading_page)));
        let sources = row;
        if (c.ai_summary) {
          if (c !== study.paper_guide) row.append(el('strong','章节导读 · AI'));
          row.append(el('p',c.ai_summary));
          sources = el('details');
          sources.className = 'study-detail';
          sources.append(el('summary','查看原文依据（'+quotes.length+'）'));
          row.append(sources);
        } else if (quotes.length) row.append(el('small','原文摘录'));
        if (!quotes.length) row.append(el('p',result.model ? '本章未生成可核对的中文导读。' : '本章没有可核对的完整原句。'));
        for (const q of quotes) sources.append(el('p',q.text),cite(q));
        return row;
      });
    }
  } else if (section==='terms') {
    for (const t of study.terms) include(t.word+' '+t.meaning,()=>{
      const row=el('article');
      row.append(el('strong',t.word),el('span',t.meaning),el('small',
        ({dsh:'DSH 模型释义',technical:'计算机术语',custom:'自定义',special:'专业词条',general:'通用词典'})[t.source]));
      row.append(cite(t),action('修改释义',()=>editPreferences(t)));
      return row;
    });
  } else if (section==='cuts') {
    for(const proof of choosing ? [] : study.proofs || []) include(proof.label,()=>{
      const row=el('article');
      row.append(el('small','已折叠 · 原文完整保留'),action(proof.label,()=>original(proof.page)));
      return row;
    });
    for (const item of choosing ? suggestions : study.removed) {
      const support = item.support || [];
      const matches = [...support.map(q=>q.text),item.reason,item.text];
      include(matches.join(' '),()=>{
        const row=el('article');
        const label=el('label');
        const box=el('input');
        box.type='checkbox';
        const picks=choosing ? omitKeys : restoreIds;
        const key=choosing ? item.choice : item.id;
        const verb=choosing ? '删去此句' : '保留此句';
        box.checked=picks.has(key);
        box.name=choosing ? 'omit' : 'keep';
        box.setAttribute('aria-label',verb+' · '+item.text);
        box.onchange=()=>{if(box.checked) picks.add(key); else picks.delete(key); updateRestore();};
        label.append(box,verb);
        row.append(el('small',(choosing?'已保留 · ':'')+item.reason),el('p',item.text),label,cite(item));
        if (support.length) {
          const details=el('details');
          details.className='cut-basis';
          details.open=!!filter && support.some(q=>q.text.toLowerCase().includes(filter));
          details.append(el('summary',(choosing || item.selection ? '查看相关原句' : '查看保留依据')+' · '+support.length+' 处'));
          for (const [i,quote] of support.entries()) {
            const entry=el('div');
            const link=cite(quote);
            link.setAttribute('aria-label','依据 '+(i+1)+'，'+link.textContent);
            entry.append(el('p',quote.text), link);
            details.append(entry);
          }
          row.append(details);
        }
        return row;
      });
    }
  } else {
    const sources = cardSources(study);
    study.deck.forEach((card,i)=>include([card.chapter,card.question,card.answer,...sources(card).map(s=>s.text)].join(' '),()=>{
      const row=el('article');
      const detail = el('details');
      detail.className = 'study-detail';
      detail.append(el('summary','查看答案'),el('p',card.answer));
      if (card.source === 'dsh') {
        detail.append(el('small','原文依据'));
        for (const s of sources(card)) detail.append(el('p',s.text),cite(s));
      }
      row.append(el('small',card.chapter),el('p',card.question),detail,action('练习第 '+(i+1)+' 张',()=>jump('flashcards',2*i+1)));
      if (card.source !== 'dsh') row.append(cite(sources(card)[0]));
      return row;
    }));
  }
  list.replaceChildren(...entries.slice(0,limit).map(fn=>fn()));
  if(limit<entries.length) list.append(action('显示更多',()=>showRows(limit+50)));
  $('#list-info').textContent=entries.length ? '共 '+entries.length+' 项' :
    filter ? '没有匹配结果' : section==='cuts'?'没有删句，正文已完整保留。':'此版本暂无可浏览的条目。';
  if (section==='cuts' && suggestions.length) {
    const info=$('#list-info');
    const next=action(choosing?'返回删句记录':'查看可选句 · '+suggestions.length,()=>{
      reviewing=!choosing;
      $('#query').value='';
      showRows();
      $('#list-info button').focus();
    });
    info.append(next);
    if (choosing) info.append(el('div','这些句子可能包含独有信息。核对上下文后再勾选，未选的原句会保留。'));
  }
  if (section==='cuts' && profile.keep.length && !choosing) {
    $('#list-info').append(action('撤销全部手动保留',()=>applyKeep([])));
  }
  if(limit===50) list.scrollTop=0;
  if ($('#restore')) updateRestore();
}
function updateRestore() {
  const changes=[];
  if (restoreIds.size) changes.push('保留 '+restoreIds.size+' 句');
  if (omitKeys.size) changes.push('删去 '+omitKeys.size+' 句');
  $('#restore').disabled=!changes.length;
  $('#restore').textContent=changes.length ? changes.join('、')+'并重新生成' :
    (reviewing?'勾选需要删去的原句':'勾选需要保留的原句');
}
// Commit a change to the retained sentences only after conversion succeeds.
// Closing the dialog or choosing another paper invalidates an outstanding edit.
let pendingRestore = null;
function lockRestore(locked) {
  for (const node of library.querySelectorAll('form, #sections, #query, #list-info, #library-list, #library-actions')) {
    node.inert = locked;
  }
}
function resetRestore() {
  pendingRestore = null;
  $('#restore-status').hidden = true;
  lockRestore(false);
}
library.onclose = () => { if (!library.open) resetRestore(); };

async function applyKeep(keep, omit=profile.omit) {
  const status = $('#restore-status');
  if (pendingRestore || !result) return;
  status.hidden = false;
  if (!$('#pending').hidden) {
    status.textContent = '请先关闭目录并应用已更改的设置，再调整删句。';
    status.focus();
    return;
  }
  const previousResult = result;
  const edit = pendingRestore = {};
  status.textContent = '正在重新生成精简版…关闭目录将取消本次更改。';
  status.focus();
  lockRestore(true);
  const active = () => pendingRestore === edit && library.open && result === previousResult;
  let data;
  try {
    data = await convert(keep,omit);
  } catch (error) {
    if (!active()) return;
    resetRestore();
    status.hidden = false;
    status.textContent = (error instanceof TypeError ? '连接失败。' : error.message) + '原版本和勾选已保留，请重试。';
    status.focus();
    return;
  }
  if (!active()) return release(data.id);
  revision++;
  profile.keep = keep;
  profile.omit = omit;
  edition = 'concise';
  resetReader();
  release(previousResult.id);
  acceptConversion(data, previousResult.positions);
  $('.scroller').focus({preventScroll:true});
}
$('#restore')?.addEventListener('click', () => {
  const items=[...result.report.study.removed,...(result.report.study.suggestions || [])];
  const selected=new Set([...profile.omit,...omitKeys]);
  const kept=new Set([...profile.keep,...restoreIds]);
  for (const row of items) {
    if (omitKeys.has(row.choice)) kept.delete(row.id);
    if (restoreIds.has(row.id) && row.choice) selected.delete(row.choice);
  }
  applyKeep([...kept],[...selected]);
});

function saveText(name,lines) {
  const link=el('a');
  link.href=URL.createObjectURL(new Blob([lines.join('\n')+'\n'],{type:'text/tab-separated-values;charset=utf-8'}));
  link.download='KnowFlip-'+name+'.tsv';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}
$('#download-list').onclick=()=>{
  const study=result.report.study;
  const cards=section==='cards';
  const sources = cardSources(study);
  const items=cards?study.deck.map(c=>{
    const quotes = sources(c).map(s=>s.text+(s.time?' （节目 '+s.time+'）':' （原文第 '+s.page+' 页）')).join('　');
    return [c.question,c.source==='dsh' ? c.answer+'　原文依据　'+quotes : quotes];
  }):study.terms.map(t=>[t.word,t.meaning]);
  const clean=s=>s.replace(/[\r\n\t]+/g,' ').trim().replace(/^([=+@-])/,"'$1");
  if(items.length) saveText(cards?'Anki':'术语表',items.map(row=>row.map(clean).join('\t')));
};

function countWords() {
  const count=$('#glossary').value.split('\n').filter(v=>v.trim()).length;
  $('#entry-count').textContent=count+' / 500';
}
$('#glossary').oninput=countWords;
function editPreferences(item) {
  library.close();
  for (const key of ['depth','words','glossary']) $('#'+key).value=profile[key];
  if ($('#compression')) {
    $('#compression').value=profile.compression;
    $('#fold').disabled=!options.elements.originals.checked;
    $('#fold').checked=profile.fold && !$('#fold').disabled;
  }
  $('#profile-error').textContent='';
  const area=$('#glossary');
  if(item) {
    const rows=area.value.split('\n').filter(line=>line.trim() && line.split(/[=\t]/,1)[0].trim().toLowerCase()!==item.word.toLowerCase());
    area.value=[...rows,item.word+'='+item.meaning].join('\n');
  }
  countWords();
  preferences.showModal();
  if(item) {
    area.focus();
    area.setSelectionRange(area.value.lastIndexOf('=')+1,area.value.length);
  }
}
$('#tune').onclick=()=>editPreferences();
$('#import-terms').onclick=()=>$('#terms-file').click();
$('#terms-file').onchange=async event=>{
  const selected=event.target.files[0];
  event.target.value='';
  if(!selected)return;
  if(selected.size>48000) {$('#profile-error').textContent='文件过大，请导入 500 条以内的 UTF-8 词表。';return;}
  const text=await selected.text();
  $('#glossary').value=[$('#glossary').value,text].filter(Boolean).join('\n');
  countWords();
};
function entries() {
  const seen=new Set();
  const rows=[];
  for (const [i,line] of $('#glossary').value.split('\n').entries()) {
    if(!line.trim())continue;
    const match=line.match(/^\s*([a-zA-Z][a-zA-Z0-9-]{0,39}(?: +[a-zA-Z0-9][a-zA-Z0-9-]{0,39}){0,7}|[一-鿿]{1,20})\s*[=\t](.+)$/);
    if(match)match[1]=match[1].replace(/ +/g,' ');
    if(!match || match[1].length>80 || !match[2].trim() || match[2].trim().length>48 || seen.has(match[1].toLowerCase())) {
      $('#profile-error').textContent='第 '+(i+1)+' 行格式不正确或词条重复。释义限 48 字。';
      $('#glossary').focus();return null;
    }
    seen.add(match[1].toLowerCase());
    rows.push([match[1],match[2].trim()]);
  }
  if(rows.length>500 || $('#glossary').value.length>12000) {
    $('#profile-error').textContent='词表最多 500 条、12000 字。';return null;
  }
  return rows;
}
$('#save-terms').onclick=()=>{
  const rows=entries();
  if(rows?.length)saveText('自定义术语',rows.map(([word,meaning])=>word+'\t'+meaning.replace(/^([=+@-])/, "'$1")));
};
$('#tuning').onsubmit=event=>{
  event.preventDefault();
  const rows=entries();
  if(!rows)return;
  for (const key of ['depth','words']) profile[key]=$('#'+key).value;
  if ($('#compression')) {
    profile.compression=$('#compression').value;
    profile.fold=$('#fold').checked;
  }
  profile.glossary=rows.map(row=>row.join('=')).join('\n');
  preferences.close();
  if (file) generate();
};

function endPractice() {
  drill=null;
  $('#drill').hidden=true;
  $('.pager').hidden=true;
}
function updateDrill() {
  $('.pager').hidden=true;
  $('#drill').hidden=false;
  const done=drill.queue.length===0;
  $('#progress').textContent=done?'本轮完成 · 共 '+drill.total+' 张':
    '剩余 '+drill.queue.length+' / '+drill.total+' 张';
  $('#reveal').hidden=done || page%2===0;
  $('#known').hidden=$('#again').hidden=done || page%2===1;
  $('#flip').hidden=done;
  $('#end-drill').textContent=done?'返回闪卡':'结束';
}
$('#practice').onclick=()=>{
  const total=result.pages/2;
  const first=Math.floor((page-1)/2);
  drill={total,queue:Array.from({length:total},(_,i)=>(first+i)%total)};
  $('.scroller').focus({preventScroll:true});
  display(first*2+1);
};
function rate(known) {
  if (!drill || !drill.queue.length || page%2 || !loading.hidden) return;
  const current=drill.queue.shift();
  if (!known) drill.queue.push(current);
  if(drill.queue.length)display(drill.queue[0]*2+1);
  else updateDrill();
  $('.scroller').focus({preventScroll:true});
}
$('#known').onclick=()=>rate(true);
$('#again').onclick=()=>rate(false);
$('#reveal').onclick=()=>{if (page%2 && loading.hidden)display(page+1); $('.scroller').focus({preventScroll:true});};
$('#end-drill').onclick=()=>{endPractice();$('#reader-bar').hidden=false;$('.pager').hidden=false;$('#flip').hidden=false;$('#practice').focus();};
function practiceKeys(event) {
  if (!drill) return false;
  if (event.key==='Escape') {$('#end-drill').click();return true;}
  if (!loading.hidden || event.repeat || !drill.queue.length) return true;
  if (event.key==='1') rate(false);
  if (event.key==='3') rate(true);
  if (event.key===' ' && event.target.tagName!=='BUTTON') {
    event.preventDefault();
    if(page%2) $('#reveal').click();
    else rate(true);
  }
  return true;
}
