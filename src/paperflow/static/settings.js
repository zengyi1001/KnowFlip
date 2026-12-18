// Only non-sensitive defaults belong in browser storage. Audio credentials stay
// in the desktop service. Each workspace keeps its own in-progress controls.
const preferenceKey = 'knowflip.workspace-defaults.v1';
const factoryDefaults = {
  size:'13', spacing:'1.65', originals:true, ocr:'',
  vocabulary:false, words:'auto', style:'professional', speed:'normal'
};
const defaultControls = [...document.querySelectorAll('#default-options [name]')];
function loadDefaults() {
  const values = {...factoryDefaults};
  try {
    const stored = JSON.parse(localStorage.getItem(preferenceKey));
    for (const input of defaultControls) {
      const key = input.name.slice(8);
      const value = stored?.[key];
      if (input.type === 'checkbox' ? typeof value === 'boolean' :
        input.type === 'radio' ? value === input.value : [...input.options].some(o=>o.value===value)) values[key]=value;
    }
  } catch { /* Private browsing may disable storage. */ }
  return values;
}

function applyWorkspaceDefaults(values=loadDefaults(), previous=null) {
  const changed = key=>!previous || values[key]!==previous[key];
  for (const key of ['size','spacing','ocr','originals','vocabulary']) {
    if (!changed(key)) continue;
    const field = options.elements[key];
    if (field.type==='checkbox') field.checked=values[key];
    else field.value=values[key];
  }
  if (changed('words')) profile.words=values.words;
  for (const key of ['style','speed']) {
    if (changed(key)) {
      for (const radio of duetPanel.querySelectorAll('input[name="'+key+'"]')) radio.checked=radio.value===values[key];
    }
  }
  $('#trace').textContent = options.elements.originals.checked ? '点击阅读版页脚可跳转至原页' : '仅在页脚标注原文页码';
  updateStudyBadge();
  updateModelHint();
  syncDuet();
}
function updateEmptyWorkspace(values,previous) {
  if (!file && !duetRequest && !linkRequest) applyWorkspaceDefaults(values,previous);
}

applyWorkspaceDefaults();
applyAudioConfig(audioConfig);
if (shell) {
  $('#voice-open').onclick = ()=>shell.openSettings('audio-model');
} else {
  const dialog = settingsDialog;
  const sections = [...dialog.querySelectorAll('section[data-group]')];
  const categories = $('#settings-categories');
  const title = $('#settings-section');
  const error = $('#settings-error');
  const saveButton = $('#settings-save');
  const reset = $('#reset-section');
  const narrow = matchMedia('(max-width:680px)');
  const form = $('#audio-form');
  const fields = form.elements;
  const clear = $('#audio-clear');
  const buttons = new Map();
  let current, original, initialAudio, clearing=false, saving=false;

  function collect() {
    const values={};
    for (const input of defaultControls) {
      if (input.type==='radio' && !input.checked) continue;
      values[input.name.slice(8)]=input.type==='checkbox' ? input.checked : input.value;
    }
    return values;
  }
  function fill(values,scope) {
    for (const input of defaultControls) {
      if (!scope.contains(input)) continue;
      const value=values[input.name.slice(8)];
      if (input.type==='radio') input.checked=input.value===value;
      else if (input.type==='checkbox') input.checked=value;
      else input.value=value;
    }
  }
  function audioData() {
    return {...Object.fromEntries(new FormData(form)),remove_token:fields.remove_token.checked};
  }
  function audioChanged() {
    return clearing || JSON.stringify(audioData())!==initialAudio;
  }
  function update() {
    const values=collect();
    const example=$('#type-example');
    example.style.fontSize=(Number(values.size)+2)+'px';
    example.style.lineHeight=values.spacing;
    const paired=fields.protocol.value==='dialogue';
    $('#audio-pair').hidden=paired;
    fields.female.disabled=fields.male.disabled=paired;
    $('#audio-endpoint').textContent=paired ? '自动追加 /audio/dialogue，双人音色由服务决定。' : '自动追加 /audio/speech，需要支持 MP3 输出。';
    fields.token.disabled=fields.remove_token.checked;
    $('#settings-model').textContent=clearing ? '待清除' : fields.model.value || '未配置';
    clear.textContent=clearing ? '撤销清除' : '清除音频配置';
    let dirty=false;
    for (const section of sections) {
      const changed=section===form.parentElement ? audioChanged() :
        [...section.querySelectorAll('[name]')].some(input=>{
          const key=input.name.slice(8);
          return values[key]!==original[key];
        });
      buttons.get(section).classList.toggle('modified',changed);
      dirty ||= changed;
    }
    saveButton.disabled=!dirty || saving;
    $('#settings-index-save').hidden=!dirty;
    reset.disabled= !current || ![...current.querySelectorAll('[name^="default-"]')].some(input=>{
      const key=input.name.slice(8);
      return values[key]!==factoryDefaults[key];
    });
  }
  function select(section,focus=false) {
    current=section;
    for (const item of sections) {
      item.hidden=item!==section;
      if (item===section) buttons.get(item).setAttribute('aria-current','true');
      else buttons.get(item).removeAttribute('aria-current');
    }
    dialog.classList.remove('at-index');
    title.textContent=section.dataset.label;
    reset.hidden=!section.closest('#default-options');
    $('#settings-scroll').scrollTop=0;
    error.textContent=section===form.parentElement ? audioConfig.error || '' : '';
    if (clearing && section===form.parentElement) error.textContent='保存后将移除音频配置和 Token，已有稿件和音频会保留。';
    update();
    if (focus) title.focus({preventScroll:true});
  }
  // Navigation, including the narrow-screen category list, follows section order.
  let group;
  for (const section of sections) {
    const {label,iconName,group:next}=section.dataset;
    if (next!==group) {
      categories.append(el('h3',next));
      group=next;
    }
    const button=el('button');
    const icon=el('span'), arrow=el('span');
    drawIcon(icon,iconName);
    drawIcon(arrow,'next');
    button.append(icon,el('span',label),arrow);
    button.setAttribute('aria-controls',section.id);
    button.onclick=()=>select(section,narrow.matches);
    categories.append(button);
    buttons.set(section,button);
  }
  function openSettings(id) {
    original=loadDefaults();
    fill(original,dialog);
    form.reset();
    for (const key of ['protocol','base_url','model','female','male']) {
      fields[key].value=audioConfig[key] || (key==='protocol' ? 'speech' : '');
    }
    fields.token.placeholder=audioConfig.has_token ? '已保存，留空沿用原密钥' : '服务无需认证时可留空';
    $('#audio-forget').hidden=!audioConfig.has_token;
    clear.hidden=!audioConfig.revision;
    clearing=false;
    current=null;
    update();
    initialAudio=JSON.stringify(audioData());
    select(sections.find(s=>s.id===id) || sections[0]);
    dialog.classList.toggle('at-index',narrow.matches && !id);
    dialog.showModal();
    if (id && narrow.matches) title.focus({preventScroll:true});
    else buttons.get(current).focus({preventScroll:true});
  }
  if (window.knowFlip) window.knowFlip.openSettings=openSettings;
  $('#settings-open').onclick=()=>openSettings();
  $('#voice-open').onclick=()=>openSettings('audio-model');
  $('#settings-privacy').onclick=()=>$('#privacy').showModal();
  $('#settings-index-save').onclick=()=>{
    dialog.classList.remove('at-index');
    saveButton.click();
  };
  $('#model-shortcut').onclick=()=>select($('#audio-model'),true);
  $('#settings-back').onclick=()=>{
    dialog.classList.add('at-index');
    buttons.get(current).focus();
  };
  $('#settings-close').onclick=$('#settings-cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{ fields.token.value=''; };
  dialog.oncancel=event=>{ if (saving) event.preventDefault(); };
  dialog.oninput=event=>{
    if (form.contains(event.target)) clearing=false;
    if (fields.remove_token.checked) fields.token.value='';
    error.textContent='';
    update();
  };
  reset.onclick=()=>{ fill(factoryDefaults,current); update(); };
  clear.onclick=()=>{ clearing=!clearing; select(current); };
  form.onsubmit=event=>{ event.preventDefault(); saveButton.click(); };
  saveButton.onclick=async()=>{
    if (saving) return;
    const values=collect();
    const changeAudio=audioChanged();
    if (changeAudio && !clearing && !form.checkValidity()) {
      select(form.parentElement,true);
      form.reportValidity();
      return;
    }
    const data=clearing ? {clear:true} : audioData();
    saving=true;
    error.textContent='';
    saveButton.textContent='保存中…';
    $('.settings-shell').inert=true;
    const other=$('#media-space')?.contentWindow;
    try {
      if (changeAudio) {
        const res=await checked(await fetch('./api/audio/settings',{
          method:'POST',headers:{'X-Document':'voice-settings-v1','Content-Type':'application/json'},
          body:JSON.stringify({...data,revision:audioConfig.revision})
        }));
        const next=await res.json();
        applyAudioConfig(next);
        other?.applyAudioConfig?.(next);
        clearing=false;
        fields.token.value='';
        initialAudio=JSON.stringify(audioData());
      }
      if (Object.keys(values).some(key=>values[key]!==original[key])) {
        localStorage.setItem(preferenceKey,JSON.stringify(values));
        updateEmptyWorkspace(values,original);
        other?.updateEmptyWorkspace?.(values,original);
      }
      dialog.close();
    } catch (err) {
      if (changeAudio && audioChanged()) select(form.parentElement);
      error.textContent=err instanceof DOMException ? '无法保存偏好，请检查本机存储空间和权限。' :
        err instanceof TypeError ? '无法连接工作台，请稍后重试。' : err.message;
    } finally {
      saving=false;
      $('.settings-shell').inert=false;
      saveButton.textContent='保存设置';
      update();
      if (dialog.open) saveButton.focus();
    }
  };
}
