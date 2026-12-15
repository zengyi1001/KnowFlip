// Keep recent versions in this page only. Persist a snapshot only on explicit save.
// IDs for the rendering service, model grants and the custom glossary never enter IDB.
const recent = shell?.recent || new Map();
const projectsDialog = $('#projects');
const projectMessage = $('#project-message');
const saveButton = $('#save-project');
let database;
let listVersion = 0;

function openStore() {
  database ??= new Promise((resolve,reject)=>{
    // Keep saved PaperFlow projects accessible on the same origin after the rename.
    const req = indexedDB.open('paperflow-projects-v1',1);
    req.onupgradeneeded = () => {
      for (const name of ['index','files']) req.result.createObjectStore(name);
    };
    req.onerror = req.onblocked = () => reject(new Error('未能打开本机存储。'));
    req.onsuccess = () => resolve(req.result);
  }).catch(err=>{ database = null; throw err; });
  return database;
}

async function stored(operation,id,record) {
  const db = await openStore();
  return new Promise((resolve,reject)=>{
    const tx = db.transaction(['index','files'],operation==='get'||operation==='list' ? 'readonly' : 'readwrite');
    const index = tx.objectStore('index'), files = tx.objectStore('files');
    let request;
    if (operation==='list') request = index.getAll();
    if (operation==='get') request = files.get(id);
    if (operation==='delete') {
      index.delete(id);
      files.delete(id);
    }
    if (operation==='save') {
      index.put(record.info,id);
      files.put(record.payload,id);
    }
    tx.oncomplete = () => resolve(request?.result);
    tx.onabort = () => reject(tx.error);
  });
}

function savePdf(blob,name,key) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = !key ? name : name.replace(/\.pdf$/i,'')+' - '+names[key]+'.pdf';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}

function saveStatus(text) {
  $('#save-status').textContent = text;
  $('#save-status').hidden = !text;
}

function updateSave() {
  const obj = result?.project;
  saveButton.disabled = !obj || obj.saved || obj.saving;
  $('#save-label').textContent = obj?.saved ? '项目已保存' : obj?.saving ? '正在保存…' : '保存项目';
}

function remember(record) {
  recent.set(record.info.id,record);
  let used = 0, n = 0;
  for (const [id,value] of [...recent].reverse()) {
    used += value.info.bytes;
    if (++n > 10 || used > 160*1024*1024) recent.delete(id);
  }
}

async function trackOutput(data) {
  updateSave();
  if (data.restored) return;
  const original = file;
  const settings = Object.fromEntries(new FormData(options));
  // The transcript form hides PDF-only controls. Leave their defaults intact
  // when a saved transcript is opened and then removed.
  if (isTranscript(original) && options.elements.originals.checked) settings.originals='on';
  const prefs = {depth:profile.depth,words:profile.words};
  const {editions,counts,quality,model,requires_model} = data;
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
  const created = Date.now();
  try {
    const [report,...copies] = await Promise.all([readReport(data), ...Object.keys(editions).map(async key=>{
      const response = await checked(await fetch('./api/document?edition='+key+'&snapshot=1',{headers:{'X-Document':data.id}}));
      return [key,await response.blob()];
    })]);
    const info = {id,created,name:original.name,editions, guides:model?.summaries || 0, overview:model?.paper_guide==='ready',
      bytes:original.size+copies.reduce((sum,[,blob])=>sum+blob.size,0)};
    const payload = {original,settings,prefs,outputs:Object.fromEntries(copies),
      data:{editions,counts,quality,model,requires_model,report,paper:data.paper}};
    data.project = {info,payload};
    if (result===data && currentDuet) includeDuet(data.project,currentDuet);
    remember(data.project);
    if (result===data) updateSave();
    if (projectsDialog.open) listProjects();
    shell?.refresh();
  } catch {
    if (result===data) saveStatus('未能暂存本次输出，请先下载 PDF。');
  } finally {
    if (result===data) $('#regenerate').disabled = !$('#pending').hidden;
  }
}

async function saveRecord(record) {
  if (!record || record.saving || record.saved) return;
  record.saving = true;
  updateSave();
  try {
    const {original} = record.payload;
    // Snapshot the bytes, not a reference to the user's mutable file on disk.
    const source = new File([await original.arrayBuffer()], original.name, {type:original.type});
    await stored('save',record.info.id,{info:record.info,payload:{...record.payload,original:source}});
    record.saved = true;
    if (record===result?.project) saveStatus('已保存到「我的项目」，可在此设备重新打开。');
    if (projectsDialog.open) await listProjects();
    shell?.refresh();
    if (!mediaSpace) $('#media-space').contentWindow.projectSaved?.(record.info.id,true);
  } catch {
    const hint = '无法保存，请检查本机存储空间或直接下载 PDF。';
    if (projectsDialog.open) projectMessage.textContent=hint;
    else saveStatus(hint);
  } finally {
    record.saving = false;
    updateSave();
  }
}

async function openProject(record) {
  if (!mediaSpace && isTranscript(record.payload.original)) {
    const target=await mediaWorkspace();
    return target.openProject(record);
  }
  if (generating || duetRequest || linkRequest) throw new Error('busy');
  const dialog=shell?.dialog || projectsDialog;
  const {original,settings,prefs,outputs,data} = record.payload;
  const form = new FormData();
  for (const [key,blob] of Object.entries(outputs)) {
    form.append(key,blob,key+'.pdf');
    form.append(key,data.editions[key]);
  }
  const before=revision;
  const response = await checked(await fetch('./api/reopen',{method:'POST',headers:{'X-Document':'snapshot'},body:form}));
  const {id} = await response.json();
  if (before!==revision || !dialog.open || generating || duetRequest || linkRequest) return release(id);
  clearModel();
  options.reset();
  for (const field of options.elements) {
    if (!field.name) continue;
    if (field.type==='checkbox') field.checked = Object.hasOwn(settings,field.name);
    else if (field.type==='radio') field.checked = field.value===settings[field.name];
    else if (Object.hasOwn(settings,field.name)) field.value=settings[field.name];
  }
  if (useModel) useModel.checked=false;
  const count=$('#study').querySelectorAll('input[name]:checked').length;
  $('#enabled').textContent=count;
  $('#enabled').hidden=!count;
  $('#trace').textContent=options.elements.originals.checked ? '点击阅读版页脚可跳转至原页' : '仅在页脚标注原文页码';
  Object.assign(profile,prefs,{glossary:''});
  edition='reading';
  dialog.close();
  (shell || window.knowFlip)?.activate(mediaSpace);
  choose(original,{...data,id,project:record,restored:true,request:Promise.resolve(data.report)});
  saveStatus('已打开历史版本。重新生成时将使用当前设置。');
}

function projectSaved(id,saved) {
  if (result?.project?.info.id!==id) return;
  result.project.saved=saved;
  updateSave();
  saveStatus(saved ? '已保存到「我的项目」。' : '已从项目列表删除。当前预览仍可下载。');
}

function projectRow(info,saved) {
  const row = el('article');
  const stamp = new Date(info.created).toLocaleString('zh-CN',{hour12:false});
  const summary = [saved?'已保存':'临时',stamp,info.archive?'已收录的 PDF':info.editions.reading+' 页'];
  if (info.duet) summary.push('中文双人播客');
  if (info.overview) summary.push('全文导读');
  if (info.guides) summary.push(info.guides+' 章导读');
  if (info.editions.flashcards) summary.push(info.editions.flashcards/2+' 张闪卡');
  row.append(el('strong',info.name),el('small',summary.join(' · ')));
  const buttons = el('div');
  buttons.className='project-buttons';
  const run = fn => async () => {
    for (const button of buttons.children) button.disabled=true;
    try {
      const record = recent.get(info.id) || {info,saved,payload:await stored('get',info.id)};
      if (!record.payload) throw new Error('missing');
      await fn(record);
    } catch (error) {
      projectMessage.textContent = error.message==='busy' ? '请等待当前任务完成。' : '无法读取项目，请刷新列表或重新导入原材料。';
    } finally {
      for (const button of buttons.children) button.disabled=false;
    }
  };
  if (info.archive) buttons.append(action('下载 PDF',run(record=>savePdf(record.payload.original,info.name,null))));
  else buttons.append(action('打开',run(openProject)));
  for (const key of Object.keys(info.editions)) {
    buttons.append(action('下载'+names[key],run(record=>savePdf(record.payload.outputs[key],info.name,key))));
  }
  if (info.duet) buttons.append(action('下载 MP3',run(record=>downloadDuet(record.payload.duet))));
  if (!saved) buttons.append(action('保存项目',run(saveRecord)));
  const remove=action('删除',()=>{
    const confirm=action('确认删除',async()=>{
      confirm.disabled=true;
      try {
        if (saved) await stored('delete',info.id);
        recent.delete(info.id);
        projectSaved(info.id,false);
        if (!mediaSpace) $('#media-space').contentWindow.projectSaved?.(info.id,false);
        await listProjects();
      } catch { projectMessage.textContent='删除未完成，请重试。'; confirm.disabled=false; }
    });
    confirm.className='danger';
    buttons.replaceChildren(action('取消',listProjects),confirm);
    buttons.firstChild.focus();
  });
  remove.className='danger';
  buttons.append(remove);
  row.append(buttons);
  return row;
}

async function listProjects() {
  const version=++listVersion;
  const query=$('#project-search').value.trim().toLowerCase();
  projectMessage.textContent='';
  const index=new Map([...recent].map(([id,r])=>[id,{info:r.info,saved:r.saved}]));
  try {
    for (const info of await stored('list')) index.set(info.id,{info,saved:true});
  } catch {
    projectMessage.textContent='本机存储不可用，仅显示临时版本。';
  }
  if (version!==listVersion) return;
  const items=[...index.values()].filter(r=>r.info.name.toLowerCase().includes(query))
    .sort((a,b)=>b.info.created-a.info.created);
  $('#project-list').replaceChildren(...items.map(r=>projectRow(r.info,r.saved)));
  if (!items.length) $('#project-list').append(el('p',query?'没有匹配的项目。':'还没有项目。导入内容后，生成的版本会显示在这里。'));
}

$('#project-search').oninput=listProjects;
$('#projects-open').onclick=()=>{
  $('#project-search').value='';
  projectsDialog.showModal();
  listProjects();
  $('#project-search').focus();
};
saveButton.onclick=()=>saveRecord(result?.project);
$('#open-guides').onclick=()=>openLibrary(false,'summaries');
$('#open-cards').onclick=()=>{ showPlayer(false); selectEdition('flashcards',1); };
$('#regenerate').onclick=()=>{
  if (!file || generating) return;
  if (modelRequested()) $('#retry-model').showModal();
  else generate();
};
$('#retry-cancel').onclick=()=>$('#retry-model').close();
$('#retry-confirm').onclick=()=>{
  $('#retry-model').close();
  if (!file || generating || !modelRequested()) return;
  clearModel();
  generate();
};

$('#archive-open').onclick=()=>$('#archive-file').click();
$('#archive-file').onchange=async event=>{
  const selected=event.target.files[0];
  event.target.value='';
  if (!selected) return;
  if (!/\.pdf$/i.test(selected.name) || selected.size>64*1024*1024 || !(await selected.slice(0,1024).text()).includes('%PDF-')) {
    projectMessage.textContent='请选择不超过 64 MB 的 PDF 文件。';
    return;
  }
  const info={id:crypto.getRandomValues(new Uint32Array(4)).join('-'),archive:true,
    name:selected.name,created:Date.now(),bytes:selected.size,editions:{}};
  $('#project-search').value='';
  await saveRecord({info,payload:{original:selected}});
};
