const API=(['127.0.0.1','localhost'].includes(location.hostname)&&location.port==='5500')?'http://127.0.0.1:8000':location.origin;

const PLATFORM_LOGOS={
  youtube:`<svg class="choice-platform-logo" viewBox="0 0 24 24" aria-hidden="true"><rect x="1" y="4" width="22" height="16" rx="5" fill="#FF0000"/><path d="M10 8.3 16.2 12 10 15.7Z" fill="#fff"/></svg>`,
  instagram:`<svg class="choice-platform-logo" viewBox="0 0 24 24" aria-hidden="true"><defs><linearGradient id="igChoice" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#FFD600"/><stop offset=".35" stop-color="#FF7A00"/><stop offset=".65" stop-color="#FF0169"/><stop offset="1" stop-color="#D300C5"/></linearGradient></defs><rect x="2" y="2" width="20" height="20" rx="6" fill="url(#igChoice)"/><rect x="6.3" y="6.3" width="11.4" height="11.4" rx="3.5" fill="none" stroke="#fff" stroke-width="1.8"/><circle cx="12" cy="12" r="2.8" fill="none" stroke="#fff" stroke-width="1.8"/><circle cx="16.3" cy="7.8" r="1.1" fill="#fff"/></svg>`,
  tiktok:`<svg class="choice-platform-logo" viewBox="0 0 24 24" aria-hidden="true"><rect width="24" height="24" rx="6" fill="#000"/><path d="M14.3 5.2c.55 2.35 1.88 3.75 4.2 3.9v2.55c-1.55.04-2.9-.45-4.16-1.36v5.15c0 3.2-2.1 5.25-5.03 5.25-3.16 0-5.17-2.47-4.63-5.37.4-2.2 2.2-3.72 4.56-3.87.35-.02.7.02 1.1.08v2.68c-.4-.12-.78-.16-1.15-.1-1.02.15-1.72.9-1.75 1.87-.03 1.04.72 1.86 1.77 1.94 1.27.1 2.12-.78 2.12-2.2V5.2h2.97Z" fill="#25F4EE" transform="translate(-.5,.3)"/><path d="M14.3 5.2c.55 2.35 1.88 3.75 4.2 3.9v2.55c-1.55.04-2.9-.45-4.16-1.36v5.15c0 3.2-2.1 5.25-5.03 5.25-3.16 0-5.17-2.47-4.63-5.37.4-2.2 2.2-3.72 4.56-3.87.35-.02.7.02 1.1.08v2.68c-.4-.12-.78-.16-1.15-.1-1.02.15-1.72.9-1.75 1.87-.03 1.04.72 1.86 1.77 1.94 1.27.1 2.12-.78 2.12-2.2V5.2h2.97Z" fill="#FE2C55" transform="translate(.5,-.2)"/><path d="M14.3 5.2c.55 2.35 1.88 3.75 4.2 3.9v2.55c-1.55.04-2.9-.45-4.16-1.36v5.15c0 3.2-2.1 5.25-5.03 5.25-3.16 0-5.17-2.47-4.63-5.37.4-2.2 2.2-3.72 4.56-3.87.35-.02.7.02 1.1.08v2.68c-.4-.12-.78-.16-1.15-.1-1.02.15-1.72.9-1.75 1.87-.03 1.04.72 1.86 1.77 1.94 1.27.1 2.12-.78 2.12-2.2V5.2h2.97Z" fill="#fff"/></svg>`
};
let videos=[]; let currentFilter='all'; let currentUser=null; let youtubeConnected=false; let youtubeCaptionsReconnect=false; let socialStatus={instagram:{connected:false},tiktok:{connected:false}}; let jobsById={};
const $=s=>document.querySelector(s); const $$=s=>document.querySelectorAll(s);
/* Navegação resiliente dos painéis do editor */
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-editor-tab]');
  if(!button)return;
  const tab=button.dataset.editorTab;
  if(!['edit','style','publication'].includes(tab))return;
  event.preventDefault();
  event.stopPropagation();
  const panelIds={edit:'editorPanelEdit',style:'editorPanelStyle',publication:'editorPanelPublication'};
  Object.entries(panelIds).forEach(([key,id])=>{
    const panel=document.getElementById(id);
    if(panel)panel.hidden=key!==tab;
  });
  document.querySelectorAll('.editor-inspector-tab[data-editor-tab]').forEach(item=>{
    const active=item.dataset.editorTab===tab;
    item.classList.toggle('active',active);
    item.setAttribute('aria-selected',String(active));
  });
  const toolbarButtons=Array.from(document.querySelectorAll('.editor-tool[data-editor-tab]'));
  const fallback=toolbarButtons.find(item=>item.dataset.editorTab===tab&&!item.dataset.focusEditor);
  const selectedToolbar=button.classList.contains('editor-tool')?button:fallback;
  toolbarButtons.forEach(item=>item.classList.toggle('active',item===selectedToolbar));
  const focusId=button.dataset.focusEditor;
  if(focusId==='captions'||focusId==='audio'){
    const target=document.getElementById(focusId==='captions'?'editorCaptionsGroup':'editorAudioGroup');
    if(target)target.scrollIntoView({behavior:'smooth',block:'center'});
  }
},true);

const titles={admin:'Administração',dashboard:'O que vamos cortar hoje?',videos:'Seus vídeos e conteúdos.',studio:'Editor de vídeos',approvals:'Só falta o seu OK.',schedule:'Publicar também pode ser automático.',settings:'Ensine seu estilo à IA.'};
function toast(msg){const t=$('#toast');t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2800)}
function greeting(){const h=new Date().getHours();return h<12?'Bom dia':h<18?'Boa tarde':'Boa noite'}
function showView(view){$$('.view').forEach(x=>x.classList.remove('active'));$(`#${view}`)?.classList.add('active');$$('.nav').forEach(x=>x.classList.toggle('active',x.dataset.view===view));let title=titles[view]||'Corta Pra Mim';if(view==='dashboard'&&currentUser){const first=String(currentUser.name||currentUser.email||'').trim().split(/\s+/)[0];if(first)title=`${greeting()}, ${first}! 👋`}$('#pageTitle').textContent=title;window.scrollTo(0,0);syncProcessingSurface(view);if(view==='schedule')loadPublications();if(view==='approvals')loadJobs();if(view==='videos')loadStorageFiles()}
$$('[data-view]').forEach(el=>el.addEventListener('click',()=>showView(el.dataset.view)));
async function api(path,opts={}){const r=await fetch(API+path,{credentials:'include',...opts,headers:{'Content-Type':'application/json',...(opts.headers||{})}});if(!r.ok){const raw=await r.text();let data=null;try{data=JSON.parse(raw)}catch{}const detail=data?.detail;const payload=(detail&&typeof detail==='object')?detail:null;const message=payload?.message||(typeof detail==='string'?detail:raw)||'Erro na API';const err=new Error(message);err.status=r.status;if(r.status===402&&payload?.code){setTimeout(()=>showUpgradeModal(payload),0);}err.code=payload?.code||null;err.detail=payload||detail;throw err}return r.json()}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
function queueError(detail) {
  return Object.assign(new Error(detail.message), {code: detail.code, status: detail.status, detail});
}
async function waitForTask(taskId, onProgress) {
  while (true) {
    let task;
    try {
      task = await api(`/api/processing/${taskId}`);
    } catch (error) {
      if (error.status && error.status < 500 && error.status !== 429) throw error;
      onProgress?.({stage: 'Aguardando reconexão com o servidor…'});
      await delay(5000);
      continue;
    }
    onProgress?.(task);
    if (task.status === 'done') return task.result;
    if (task.status === 'failed') throw queueError(task.error);
    await delay(2200);
  }
}
async function enqueueTask(path, options) {
  const headers = {...options.headers, 'Idempotency-Key': Array.from(
    crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')
  ).join('')};
  for (let attempt = 0; ; attempt++) {
    try {
      return await api(path, {...options, headers});
    } catch (error) {
      if (attempt >= 2 || (error.status && error.status < 500)) throw error;
      await delay(1500 * (attempt + 1));
    }
  }
}
async function queuedApi(path, options, onProgress) {
  const {task_id} = await enqueueTask(path, options);
  return waitForTask(task_id, onProgress);
}
function automaticTaskKey() {
  return `cpm.processing:${currentUser?.email || currentUser?.sub || ''}`;
}
function readAutomaticTask() {
  try { return localStorage.getItem(automaticTaskKey()); } catch { return null; }
}
function storeAutomaticTask(taskId) {
  try {
    if (taskId) localStorage.setItem(automaticTaskKey(), taskId);
    else localStorage.removeItem(automaticTaskKey());
  } catch {}
}
function connect(){location.href=API+'/auth/youtube'}
function applyYoutubeScopeState(){
  if(!youtubeConnected||!youtubeCaptionsReconnect)return;
  if($('#dashboardYoutubeStatus')) $('#dashboardYoutubeStatus').textContent='⚠ Reconectar para liberar legendas';
  if($('#connectSide')){$('#connectSide').textContent='↻ Reconectar';$('#connectSide').onclick=connect}
  if($('#dashboardYoutubeBtn')){$('#dashboardYoutubeBtn').textContent='↻ Reconectar';$('#dashboardYoutubeBtn').disabled=false;$('#dashboardYoutubeBtn').onclick=connect}
}
['#connectTop','#connectSide','#connectCard'].forEach(id=>$(id)?.addEventListener('click',connect));
window.connectInstagram=()=>location.href=API+'/auth/instagram';
window.connectTikTok=()=>location.href=API+'/auth/tiktok';

function renderUser(user){
  currentUser=user;
  $('#userName').textContent=user.name||user.email||'Conta Google'; if($('#userNameMenu')) $('#userNameMenu').textContent=user.name||user.email||'Conta Google';
  $('#userEmail').textContent=user.email||'';
  const avatar=$('#userAvatar');
  if(user.picture){avatar.style.backgroundImage=`url('${user.picture}')`;avatar.textContent='';avatar.classList.add('has-photo')}
  else{avatar.textContent=(user.name||user.email||'U').slice(0,1).toUpperCase()}
  const first=String(user.name||user.email||'').trim().split(/\s+/)[0];
  if($('#dashboard')?.classList.contains('active')&&first) $('#pageTitle').textContent=`${greeting()}, ${first}! 👋`;
}

async function init(){
  try{
    const me=await api('/api/me');
    renderUser(me);
  }catch(e){
    if(e.status===401){location.href='home.html?login=required';return}
    $('#apiStatus').textContent='API OFF';toast(location.hostname.includes('onrender.com')?'O servidor beta está indisponível. Tente novamente em instantes.':'Inicie o backend em 127.0.0.1:8000');return;
  }
  try{
    const s=await api('/api/status');
    $('#apiStatus').classList.add('online');
    youtubeConnected=!!s.connected;
    youtubeCaptionsReconnect=!!(s.connected&&s.captions_scope_known&&s.captions_scope_ready===false);
    $('#apiStatus').textContent=s.connected?(youtubeCaptionsReconnect?'YOUTUBE · REAUTORIZAR':'YOUTUBE ON'):'API ON';
    if($('#dashboardYoutubeStatus')) $('#dashboardYoutubeStatus').textContent=s.connected?'✓ Conectado':'Não conectado';
    if($('#distributionYoutube')){$('#distributionYoutube').textContent=s.connected?'● Conectado':'○ Não conectado';$('#distributionYoutube').className=s.connected?'online':'offline'}
    document.querySelector('.connection-card.youtube')?.classList.toggle('connected',!!s.connected);
    if(s.connected){
      if($('#connectSide')) $('#connectSide').textContent='✓ Conectado';
      await loadChannel(); await loadVideos(); applyYoutubeScopeState();
    }else{
      if($('#connectSide')) $('#connectSide').textContent='Conectar';
      if($('#dashboardYoutubeBtn')){$('#dashboardYoutubeBtn').textContent='Conectar';$('#dashboardYoutubeBtn').onclick=connect}
      $('#videoGrid').innerHTML='<div class="empty panel">Conecte o YouTube para sincronizar automaticamente seus vídeos e lives.</div>';
    }
    await loadSocialStatus();
    await loadJobs();
  }catch(e){console.error(e)}
  restoreAutomaticProcessing();
  const qs=new URLSearchParams(location.search);
  if(qs.get('connected')){const who=qs.get('connected');history.replaceState({},'',location.pathname);toast(who==='instagram'?'Instagram conectado ✓':who==='tiktok'?'TikTok conectado ✓':'YouTube conectado ✂');loadSocialStatus()}
  if(qs.get('login')){history.replaceState({},'',location.pathname);toast('Login realizado com sua Conta Google ✓')}
}

async function loadSocialStatus(){
  try{socialStatus=await api('/api/social/status');
    const ig=!!socialStatus.instagram?.connected,tt=!!socialStatus.tiktok?.connected;
    const igCard=document.querySelector('.connection-card.instagram'),ttCard=document.querySelector('.connection-card.tiktok');
    igCard?.classList.toggle('connected',ig);ttCard?.classList.toggle('connected',tt);
    const igStatus=$('#dashboardInstagramStatus'),ttStatus=$('#dashboardTikTokStatus');
    if(igStatus)igStatus.textContent=ig?'✓ Conectado':'Não conectado';if(ttStatus)ttStatus.textContent=tt?'✓ Conectado':'Não conectado';
    const igBtn=$('#dashboardInstagramBtn'),ttBtn=$('#dashboardTikTokBtn');
    if(igBtn){igBtn.disabled=false;igBtn.textContent=ig?'✓ Conectado':'Conectar';igBtn.onclick=ig?null:connectInstagram}
    if(ttBtn){ttBtn.disabled=false;ttBtn.textContent=tt?'✓ Conectado':'Conectar';ttBtn.onclick=tt?null:connectTikTok}
    const di=$('#distributionInstagram'),dt=$('#distributionTikTok');
    if(di){di.textContent=ig?'● Conectado':'○ Não conectado';di.className=ig?'online':'offline'}
    if(dt){dt.textContent=tt?'● Conectado':'○ Não conectado';dt.className=tt?'online':'offline'}
  }catch(e){console.error(e)}
}
async function loadChannel(){try{const c=await api('/api/channel');if($('#channelName'))$('#channelName').textContent=c.title;if($('#channelState'))$('#channelState').innerHTML=`<div class="yt-circle">▶</div><p><b>${c.subscriberCount}</b> inscritos · ${c.videoCount} vídeos<br>${c.viewCount} visualizações</p><button class="ghost" onclick="showView('videos')">Abrir biblioteca</button>`;if($('#dashboardYoutubeAccount'))$('#dashboardYoutubeAccount').textContent=`${c.title} · ${c.subscriberCount} inscritos`;if($('#dashboardYoutubeBtn')){$('#dashboardYoutubeBtn').textContent='✓ Conectado';$('#dashboardYoutubeBtn').onclick=null}}catch(e){console.error(e)}}
async function loadVideos() {
  try {
    const uploads = await api('/api/videos');
    let lives = [];
    let liveWarning = false;
    try { lives = await api('/api/lives'); } catch (error) {
      console.warn('Não consegui consultar as lives:', error?.status);
      liveWarning = true;
    }
    const unique = new Map(uploads.map(video => [video.id, video]));
    for (const live of lives) unique.set(live.id, {...unique.get(live.id), ...live});
    videos = [...unique.values()].sort((a,b)=>String(b.publishedAt||'').localeCompare(String(a.publishedAt||'')));
    if (liveWarning) toast('Vídeos carregados. Não consegui consultar as lives; tente Atualizar.');
    const select = $('#sourceVideo');
    const previous = select.selectedOptions[0];
    const options = videos.map(video => new Option(video.title, video.id));
  
    select.replaceChildren(new Option('Selecione um vídeo ou live', ''), ...options);
    if (previous?.value && videos.some(video => video.id === previous.value)) select.value = previous.value;
    renderVideos();
  } catch (error) {
    $('#videoGrid').innerHTML = '<div class="empty panel">Não consegui carregar os vídeos. Confira a conexão com o YouTube.</div>';
  }
}
function renderVideos(){const list=currentFilter==='all'?videos:videos.filter(v=>v.kind===currentFilter);$('#videoGrid').innerHTML=list.length?list.map(v=>`<article class="video-card"><div class="thumb" style="background-image:url('${v.thumbnail||''}')"><span class="kind">${v.kind==='live'?'● LIVE':'▶ VÍDEO'}</span><span class="duration">${v.duration||'—'}</span></div><div class="video-info"><h3>${escapeHtml(v.title)}</h3><div class="video-meta"><span>${formatDate(v.publishedAt)}</span><span>${v.views||''}</span></div><button class="primary" onclick="useVideo('${v.id}')">✦ Criar cortes</button></div></article>`).join(''):'<div class="empty panel">Nada por aqui.</div>'}
$$('.tab').forEach(t=>t.addEventListener('click',()=>{$$('.tab').forEach(x=>x.classList.remove('active'));t.classList.add('active');currentFilter=t.dataset.filter;renderVideos()}));
$('#refreshVideos')?.addEventListener('click', loadVideos);
window.useVideo = id => {
  const video = videos.find(item => item.id === id);
  if (!video) return;
  selectYoutubeVideo(id, video.title);
  $('#sourceVideo').closest('details').open = true;
  showView('studio');
  setCutMode('guided');
};
$('#quantity')?.addEventListener('input',e=>$('#qtyValue').textContent=`${e.target.value} cortes`);
function selectYoutubeVideo(id, title) {
  setStudioSource('youtube');
  const select = $('#sourceVideo');
  if (![...select.options].some(option => option.value === id)) select.add(new Option(title, id));
  const origin = $('#sourceOriginBadge');
  if (origin) origin.hidden = true;
  $('#autoUploadStatus').hidden = true;
  select.value = id;
}
let studioSource='file';
function setStudioSource(kind){
  if (studioSource !== kind) {
    editorSourceRequestSequence++;
    document.querySelector('.studio-grid-revised')?.classList.remove('source-loaded');
    if (cutMode === 'guided') $('#inlineEditorBody').hidden = true;
    hideSourceUpload();
    stopGuidedPreviewTimer();
    if (kind === 'file') {
      guidedSource = null;
      $('#inlineLoading').hidden = true;
      ytGuidedPlayer?.pauseVideo?.();
    } else {
      $('#guidedVideo')?.pause();
    }
  }
  studioSource=kind;
  $('#sourceFileChoice')?.classList.toggle('active',kind==='file');
  $('#sourceYoutubeChoice')?.classList.toggle('active',kind==='youtube');
  $('#sourceFileChoice')?.setAttribute('aria-pressed',String(kind==='file'));
  $('#sourceYoutubeChoice')?.setAttribute('aria-pressed',String(kind==='youtube'));
  $('#standaloneFilePanel').hidden=kind!=='file';
  $('#youtubeSourcePanel').hidden=kind!=='youtube';
  document.querySelector('.youtube-fallback')?.toggleAttribute('hidden',kind!=='youtube');
  $('#createCutsBtn').disabled=processingRunning;
  if(kind==='file')setCreateState('','Selecione MP4/MOV. O arquivo será enviado ao iniciar a criação dos cortes.');
  else setCreateState('','');
}
$('#sourceFileChoice')?.addEventListener('click',()=>setStudioSource('file'));
$('#sourceYoutubeChoice')?.addEventListener('click',()=>{setStudioSource('youtube');if(cutMode==='guided')prepareInlineEditor()});
function refreshStudioFile(){
  const file=$('#standaloneFile')?.files?.[0];
  $('#studioFileName').textContent=file?.name||'Clique para escolher um vídeo';
  $('#studioFileSize').textContent=file?`${(file.size/1048576).toLocaleString('pt-BR',{maximumFractionDigits:1})} MB`:'MP4 ou MOV';
  $('#clearStudioFile').hidden=!file;
  $('#studioFileField')?.classList.toggle('has-file',!!file);
}
$('#chooseStudioFile')?.addEventListener('click',()=>$('#standaloneFile')?.click());
$('#clearStudioFile')?.addEventListener('click',()=>{const input=$('#standaloneFile');if(input)input.value='';refreshStudioFile()});
$('#standaloneFile')?.addEventListener('change',()=>{refreshStudioFile();if($('#standaloneFile')?.files?.[0])toast('Arquivo selecionado. Pronto para criar cortes!');});
refreshStudioFile();



let processingTimer=null,processingStarted=0,processingNotify=false,processingRunning=false,processingState='idle';
const processingMilestones=[0,8,10,43,55,98];
let processingProgress=0,processingStage='Preparando envio…';
function showTaskProgress(task) {
  processingProgress=task.progress??processingProgress;
  processingStage=task.stage||processingStage;
  updateProcessingUI(Math.floor((Date.now()-processingStarted)/1000));
}
function processingVideoInfo(){const id=$('#sourceVideo')?.value||'';const opt=$('#sourceVideo')?.selectedOptions?.[0];return {id,title:(opt?.textContent||'Seu vídeo').trim()}}
function currentViewId(){return document.querySelector('.view.active')?.id||'dashboard'}
function syncProcessingSurface(view=currentViewId()){
  const o=$('#processingOverlay'),dock=$('#processingDock');
  const hasProcess=processingState!=='idle';
  if(o)o.hidden=!(hasProcess&&view==='studio');
  if(dock)dock.hidden=!(hasProcess&&view!=='studio');
}
function updateProcessingUI(elapsed){
  const pct=processingProgress;
  const steps=$$('#processingSteps .cpm-step');let active=0;processingMilestones.forEach((m,i)=>{if(pct>=m)active=i});
  steps.forEach((x,i)=>{x.classList.toggle('done',i<active);x.classList.toggle('active',i===active);const st=x.querySelector('strong');if(st)st.textContent=i<active?'✓ Concluído':i===active?'Em andamento…':'Aguardando…'});
  if($('#processingBar'))$('#processingBar').style.width=`${pct}%`;if($('#processingPercent'))$('#processingPercent').textContent=`${pct}%`;
  const mm=String(Math.floor(elapsed/60)).padStart(2,'0'),ss=String(elapsed%60).padStart(2,'0');if($('#processingElapsed'))$('#processingElapsed').textContent=`${mm}:${ss}`;
  if($('#processingEta'))$('#processingEta').textContent=processingStage;
  if($('#processingDockMeta'))$('#processingDockMeta').textContent=`${processingStage} · ${pct}% · ${mm}:${ss}`;
}
function openProcessing(){
  const o=$('#processingOverlay');if(!o)return;const v=processingVideoInfo();processingRunning=true;processingState='running';o.classList.remove('error','done');
  const dock=$('#processingDock');if(dock){dock.classList.remove('done','error')}
  const result=$('#processingResultMessage');if(result){result.hidden=true;result.textContent='';result.className='cpm-processing-result'}
  if($('#processingFrame')){$('#processingFrame').src=v.id?`https://i.ytimg.com/vi/${encodeURIComponent(v.id)}/hqdefault.jpg`:''}if($('#processingVideoName'))$('#processingVideoName').textContent=v.title;
  if($('#processingDockTitle'))$('#processingDockTitle').textContent=`IA analisando: ${v.title}`;
  if('Notification'in window&&Notification.permission==='granted')processingNotify=true;
  processingProgress=0;processingStage='Preparando envio…';processingStarted=Date.now();updateProcessingUI(0);clearInterval(processingTimer);processingTimer=setInterval(()=>updateProcessingUI(Math.floor((Date.now()-processingStarted)/1000)),1000);
  showView('studio');syncProcessingSurface('studio');
}
function finishProcessing(ok=true,detail=''){
  clearInterval(processingTimer);processingTimer=null;processingRunning=false;processingState=ok?'done':'error';const o=$('#processingOverlay');const dock=$('#processingDock');const result=$('#processingResultMessage');
  if(ok){
    $$('#processingSteps .cpm-step').forEach(x=>{x.classList.remove('active');x.classList.add('done');const st=x.querySelector('strong');if(st)st.textContent='✓ Concluído'});
    if($('#processingBar'))$('#processingBar').style.width='100%';if($('#processingPercent'))$('#processingPercent').textContent='100%';if($('#processingEta'))$('#processingEta').textContent='Pronto! Seus cortes chegaram ✨';
    if(result){result.hidden=false;result.className='cpm-processing-result ok';result.innerHTML='<b>✓ Processamento concluído</b><span>Seus cortes chegaram ✨</span>'}
    if($('#processingDockMeta'))$('#processingDockMeta').textContent='Pronto! Seus cortes chegaram ✨';if($('#processingDockTitle'))$('#processingDockTitle').textContent='Processamento concluído';if(dock)dock.classList.add('done');
    if(processingNotify&&'Notification'in window&&Notification.permission==='granted')new Notification('Corta Pra Mim',{body:'Pronto! Seus cortes chegaram ✂'});toast('Pronto! Seus cortes chegaram ✨');setTimeout(()=>{if(processingState==='done'){resetProcessingSurface();showView('studio')}},2600);
  }else{
    if(o)o.classList.add('error');if($('#processingEta'))$('#processingEta').textContent='Não consegui concluir o processamento.';
    if(result){result.hidden=false;result.className='cpm-processing-result error';result.innerHTML=`<b>⚠ Não consegui concluir</b><span>${escapeHtml(detail||'Confira o detalhe e tente novamente.')}</span><div class="cpm-result-actions"><button class="primary" type="button" onclick="retryProcessing()">↻ Tentar novamente</button><button class="ghost" type="button" onclick="closeProcessing()">Fechar</button></div>`}
    if($('#processingDockTitle'))$('#processingDockTitle').textContent='Não consegui concluir';if($('#processingDockMeta'))$('#processingDockMeta').textContent='Volte ao Estúdio IA para ver o erro';if(dock)dock.classList.add('error');toast('O processamento não foi concluído');
  }
  syncProcessingSurface();
}
function resetProcessingSurface(){
  clearInterval(processingTimer);processingTimer=null;processingRunning=false;processingState='idle';
  const o=$('#processingOverlay'),dock=$('#processingDock'),result=$('#processingResultMessage');
  if(o){o.hidden=true;o.classList.remove('error','done')}
  if(dock){dock.hidden=true;dock.classList.remove('error','done')}
  if(result){result.hidden=true;result.textContent='';result.className='cpm-processing-result'}
  setCreateState('', '');
}
function closeProcessing(){
  if(processingState==='running'){ syncProcessingSurface('studio'); return; }
  resetProcessingSurface();showView('studio');
}
function retryProcessing(){
  resetProcessingSurface();showView('studio');
  const btn=$('#createCutsBtn');
  if(btn){setTimeout(()=>btn.click(),50)}
}
window.retryProcessing=retryProcessing;
$('#processingClose')?.addEventListener('click',closeProcessing);
$('#processingDock')?.addEventListener('click',()=>showView(processingState==='done'?'approvals':'studio'));
$('#notifyWhenReady')?.addEventListener('click',async()=>{
  const b=$('#notifyWhenReady');
  if(!('Notification'in window)){processingNotify=false;toast('Este navegador não suporta notificações. O andamento continua disponível no Estúdio IA.');return}
  try{
    const p=Notification.permission==='granted'?'granted':await Notification.requestPermission();processingNotify=p==='granted';
    if(processingNotify){b?.classList.add('enabled');if(b)b.querySelector('b').textContent='✓ Aviso ativado';const sm=b?.querySelector('small');if(sm)sm.textContent='Pode continuar nesta tela ou navegar pelo menu. Avisaremos quando terminar.';toast('Aviso ativado 🔔')}
    else{toast('Notificação não autorizada. Você ainda pode acompanhar pelo Estúdio IA.')}
  }catch(e){processingNotify=false;toast('Não consegui ativar a notificação.')}
});

function setCreateState(kind,message){
  const box=$('#createStatus');
  if(!box)return;
  if(!message){box.hidden=true;box.textContent='';box.className='create-status';return}
  box.hidden=false;box.textContent=message;box.className=`create-status${kind?` ${kind}`:''}`;
}
function applyAutoFormatPreset(){
  const format=$('#autoFormat')?.value||'short';
  const min=$('#minSec'),max=$('#maxSec'),help=$('#autoFormatHelp'),title=$('#autoPresetTitle');
  if(format==='horizontal'){
    if(min){min.min=60;min.max=1200;min.value=300}
    if(max){max.min=60;max.max=1200;max.value=600}
    if(help)help.textContent='A IA procura um bloco completo de 5 a 10 minutos, com começo, desenvolvimento e fechamento.';
    if(title)title.textContent='Vídeos inteligentes · 16:9';
  }else{
    if(min){min.min=10;min.max=180;min.value=25}
    if(max){max.min=10;max.max=180;max.value=55}
    if(help)help.textContent='A IA procura momentos rápidos, independentes e com gancho forte.';
    if(title)title.textContent='Shorts inteligentes';
  }
}
$('#autoFormat')?.addEventListener('change',applyAutoFormatPreset);
document.querySelectorAll('input[name="coverType"]').forEach(el=>el.addEventListener('change',()=>{const box=document.querySelector('#thumbnail');if(box)box.checked=document.querySelector('input[name="coverType"]:checked')?.value==='ai';}));
$('#jobForm')?.addEventListener('submit',async e=>{
  e.preventDefault();
  if(processingRunning)return;
  if(studioSource==='file' && cutMode==='guided'){await openManualUpload();return;}
  if(cutMode==='guided'){
    $('#openGuidedEditor')?.click();
    return;
  }
  if(studioSource!=='file'&&!youtubeConnected){toast('Conecte o seu canal do YouTube');return}
  const payload={video_id:studioSource==='file'?'':$('#sourceVideo').value,format:$('#autoFormat')?.value||'short',min_seconds:+$('#minSec').value,max_seconds:+$('#maxSec').value,quantity:+$('#quantity').value,focus:$('#focus').value,keywords:$('#keywords').value.split(',').map(x=>x.trim()).filter(Boolean),approval_mode:$('#approval').value,create_subtitles:!!$('#autoCutCaptions')?.checked,cover_type:document.querySelector('input[name="coverType"]:checked')?.value||'none',source_mode:'youtube_auto'};
  if(studioSource!=='file'&&!payload.video_id){toast('Escolha um vídeo ou live do seu canal');return}
  if(payload.min_seconds>payload.max_seconds){toast('A duração mínima não pode ser maior que a máxima');return}
  const btn=$('#createCutsBtn');
  if(btn){btn.disabled=true;btn.textContent='🤖 IA analisando o vídeo…'}
  setCreateState('', studioSource==='file'?'Enviando seu arquivo e preparando a transcrição para a IA…':'Consultando o YouTube e preparando a análise. A renderização usa o arquivo original.');
  openProcessing();
  // Garante que o overlay seja pintado pelo navegador antes da chamada longa ao backend.
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  try{
    if(studioSource==='file'){
      const file=$('#standaloneFile')?.files?.[0];
      if(!file)throw new Error('Escolha um arquivo MP4 ou MOV antes de continuar.');
      const form=new FormData();form.append('file',file);
      const response=await fetch(API+'/api/sources/upload',{method:'POST',credentials:'include',body:form});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:(data.detail?.message||'Falha ao enviar o arquivo.'));
      payload.video_id=data.video_id;payload.video_url=null;payload.source_mode='upload';
      setCreateState('', 'Arquivo recebido. A IA está transcrevendo e selecionando os melhores momentos…');
    }
    const {task_id} = await enqueueTask('/api/jobs', {method:'POST', body:JSON.stringify(payload)});
    storeAutomaticTask(task_id);
    await completeAutomaticTask(task_id);
  } catch (error) {
    showAutomaticError(error);
  } finally {
    if (btn) { btn.disabled=false; btn.textContent='✦ Analisar e criar cortes'; }
  }
});
function showAutomaticError(error) {
  if (error.code === 'SOURCE_UPLOAD_REQUIRED') {
    const fallback = document.querySelector('.youtube-fallback');
    fallback?.removeAttribute('hidden');
    fallback?.setAttribute('open', '');
  }
  if (error.code === 'YOUTUBE_RECONNECT_REQUIRED') {
    youtubeCaptionsReconnect = true;
    applyYoutubeScopeState();
  }
  if (error.status === 402) showUpgradeModal(error.detail || {});
  setCreateState('error', error.message || 'Não consegui criar os cortes.');
  finishProcessing(false, error.message);
}
async function completeAutomaticTask(taskId) {
  let result;
  try {
    result = await waitForTask(taskId, showTaskProgress);
  } finally {
    storeAutomaticTask(null);
  }
  const n = result.created.length;
  setCreateState('ok', `${n} ${n === 1 ? 'corte pronto' : 'cortes prontos'} para revisão.`);
  if (result.caption_warning) {
    youtubeCaptionsReconnect = true;
    applyYoutubeScopeState();
  }
  await loadJobs();
  finishProcessing(true);
}
async function restoreAutomaticProcessing() {
  const taskId = readAutomaticTask();
  if (!taskId || processingRunning) return;
  openProcessing();
  const button = $('#createCutsBtn');
  if (button) button.disabled = true;
  try {
    await completeAutomaticTask(taskId);
  } catch (error) {
    showAutomaticError(error);
  } finally {
    if (button) button.disabled = false;
  }
}
function approvalDefaultTitle(job){const t=String(job?.approval_draft?.title||job?.post_title||job?.title||'').trim();if(t&&!/^Novo Short(?: #Shorts)?$/i.test(t))return t;const reason=String(job?.ai_reason||'').trim().replace(/[.!?].*$/,'').slice(0,72);return reason||'Momento em destaque'}
function approvalDefaultDescription(job){if(typeof job?.approval_draft?.description==='string')return job.approval_draft.description;const post=[job?.post_description,job?.hashtags].map(x=>String(x||'').trim()).filter(Boolean).join('\n\n');if(post)return post;const c=String(job?.caption||'').trim();return c?`${c}\n\n#Shorts`:'Corte criado com Corta Pra Mim.\n\n#Shorts'}
function approvalCard(job){
  const isShort=job.type==='Short';
  const youtubeLabel=isShort?'YouTube Shorts':'YouTube Video';
  return `<article class="approval-card panel" data-approval-job="${job.id}">
    <div class="approval-preview">${job.preview_url&&job.media_available!==false?`<video controls preload="metadata" poster="${job.cover_url?API+escapeHtml(job.cover_url):''}" src="${API}${job.preview_url}"></video>`:''}<span>${({short:'9:16',horizontal:'16:9',square:'1:1',portrait:'4:5'})[job.format]||(isShort?'9:16':'16:9')}</span></div>
    <div class="approval-main">
      ${job.media_available===false?'<p class="muted">Arquivo indisponível ou expirado; histórico preservado.</p>':job.media_protected?'<p class="muted">Arquivo protegido por publicação pendente.</p>':job.media_expires_at?`<p class="muted">Disponível até ${new Date(job.media_expires_at*1000).toLocaleString('pt-BR')}${job.media_expires_at*1000-Date.now()<86400000?' — expira em breve':''}. Baixe antes da exclusão.</p>`:''}
      <div class="approval-head"><div><small>${escapeHtml(job.source_mode?.startsWith('guided')?'CORTE GUIADO':'CORTE AUTOMÁTICO')}</small><h3>${escapeHtml(job.title)}</h3><span>${fmtTime(job.start_seconds)} → ${fmtTime(job.end_seconds)} · ${escapeHtml(job.duration||'')}${job.score!=null?` · IA ${job.score}/100`:''}</span>${job.ai_reason?`<p class="ai-reason">✦ ${escapeHtml(job.ai_reason)}</p>`:''}${job.subtitles_burned?`<p class="ai-reason">CC Legenda automática sincronizada</p>`:''}${job.subtitle_warning?`<p class="ai-reason">${escapeHtml(job.subtitle_warning)}</p>`:''}</div><b>${isShort?'SHORT':'VÍDEO'}</b></div>
      <div class="approval-publish-fields">
        <label>Título no YouTube<input class="approval-title" maxlength="100" value="${escapeHtml(approvalDefaultTitle(job))}"></label>
        <label>Descrição<textarea class="approval-description" maxlength="5000" rows="3">${escapeHtml(approvalDefaultDescription(job))}</textarea></label>
        <div class="approval-meta-row"><label>Privacidade<select class="approval-privacy"><option value="public" ${job.approval_draft?.privacy_status==='public'?'selected':''}>Público</option><option value="unlisted" ${job.approval_draft?.privacy_status==='unlisted'?'selected':''}>Não listado</option><option value="private" ${!job.approval_draft||job.approval_draft.privacy_status==='private'?'selected':''}>Privado</option></select></label><label class="kids-check"><input class="approval-kids" type="checkbox" ${job.approval_draft?.made_for_kids?'checked':''}> Conteúdo para crianças</label></div>
      </div>
      <div class="approval-actions">
        <button class="ghost approval-save-draft" type="button" onclick="saveApprovalDraft(${job.id})">▣ Salvar rascunho</button>
        <button class="primary approve-publish-main" type="button" onclick="openPublishDrawer(${job.id},false)">✓ Aprovar/Publicar</button>
        <button class="ghost" type="button" onclick="openPublishDrawer(${job.id},true)">🕒 Aprovar e Agendar</button>
        <button class="danger" type="button" onclick="reject(${job.id})">❌ Reprovar</button>
        ${(job.format==='short'||!job.format&&isShort)?`<button class="ghost" type="button" onclick="toggleShortEditor(${job.id})">✎ Editar</button>`:''}
        <button class="ghost download-action" type="button" onclick="downloadCut(${job.id})">⬇ Baixar</button>
        ${job.cover_url?`<a class="ghost" href="${API}${escapeHtml(job.cover_url)}" download="capa-corta-pra-mim.jpg">⬇ Baixar capa</a>`:''}
        ${job.cover_type==='frame'?`<button class="ghost" type="button" onclick="downloadApprovalFrame(${job.id})">▧ Usar frame atual</button>`:''}
        ${job.cover_warning?`<small>${escapeHtml(job.cover_warning)}</small>`:''}
      </div>
      <div class="publish-drawer" hidden>
        <div class="publish-drawer-head"><div><h4 class="publish-drawer-title">Publicar corte</h4><p>Escolha onde este conteúdo deve sair.</p></div><button class="ghost" type="button" onclick="closePublishDrawer(${job.id})">×</button></div>
        <div class="platform-picker">
          <label class="platform-choice"><input type="checkbox" class="platform-youtube" checked><span><b>▶ ${youtubeLabel}</b><small>Conectado e funcional</small></span></label>
          <label class="platform-choice ${isShort?'':'disabled'}"><input type="checkbox" ${isShort?'':'disabled'} class="platform-youtube-alt"><span><b class="platform-choice-name">${PLATFORM_LOGOS.youtube}${isShort?'YouTube Video':'YouTube Shorts'}</b><small>${isShort?'Outro formato':'Formato vertical'}</small></span></label>
          <label class="platform-choice"><input type="checkbox" class="platform-instagram" ${socialStatus.instagram?.connected?'':'disabled'}><span><b class="platform-choice-name">${PLATFORM_LOGOS.instagram}Instagram Reels</b><small>${socialStatus.instagram?.connected?'Conectado':'Conecte no Dashboard'}</small></span></label>
          <label class="platform-choice disabled"><input type="checkbox" disabled><span><b class="platform-choice-name">${PLATFORM_LOGOS.instagram}Instagram Post</b><small>Foto/carrossel em próxima etapa</small></span></label>
          <label class="platform-choice"><input type="checkbox" class="platform-tiktok" ${socialStatus.tiktok?.connected?'':'disabled'}><span><b class="platform-choice-name">${PLATFORM_LOGOS.tiktok}TikTok</b><small>${socialStatus.tiktok?.connected?'Conectado':'Conecte no Dashboard'}</small></span></label>
        </div>
        <p class="future-note">YouTube, Instagram Reels e TikTok usam as APIs oficiais. Na beta não auditada, o TikTok pode limitar posts a privado.</p>
        <div class="approval-schedule multi" hidden>
          <div class="approval-schedule-fields">
            <label>Data da publicação<input class="approval-date" type="hidden"><button class="calendar-trigger" type="button" onclick="toggleApprovalCalendar(${job.id})">📅 <span class="calendar-trigger-text">Escolher data</span></button><div class="approval-calendar" hidden><div class="calendar-head"><button type="button" onclick="shiftApprovalMonth(${job.id},-1)">‹</button><b class="calendar-month"></b><button type="button" onclick="shiftApprovalMonth(${job.id},1)">›</button></div><div class="calendar-week"><span>D</span><span>S</span><span>T</span><span>Q</span><span>Q</span><span>S</span><span>S</span></div><div class="calendar-days"></div></div></label>
            <label>Horário<input class="approval-time" type="time" step="60"></label>
          </div>
        </div>
        <div class="publish-actions-final"><button class="ghost" type="button" onclick="closePublishDrawer(${job.id})">Cancelar</button><button class="primary publish-confirm" type="button" onclick="confirmPlatformPublish(${job.id})">▶ Publicar agora</button></div>
      </div>
      ${isShort?`<div class="short-editor" hidden style="margin-top:14px;padding:14px;border:1px solid rgba(170,220,110,.22);border-radius:12px;background:rgba(5,10,5,.35)">
        <b>Editar corte</b><p class="ai-reason">Revise as legendas por trecho, confira a prévia e ajuste o enquadramento. O vídeo só será renderizado novamente quando você confirmar.</p>
        <div class="caption-editor-head"><span>Legendas</span><small>Edite o texto sem alterar os tempos</small></div><div class="caption-segments"></div>
        <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-top:10px"><label>Layout<select class="short-layout"><option value="auto">Auto: gameplay + reação</option><option value="gameplay">Somente gameplay</option><option value="gameplay_creator">Gameplay + youtuber fixo</option></select></label><label>Foco do gameplay<input class="short-crop" type="range" min="0" max="100" value="50"></label><label>Estilo da legenda<select class="caption-preset"><option value="clean">Clean</option><option value="creator">Creator</option><option value="gaming">Gaming</option><option value="impact">Impacto</option></select></label><label>Safe zone<select class="safe-zone"><option value="all">YouTube + Reels + TikTok</option><option value="youtube">YouTube Shorts</option><option value="instagram">Instagram Reels</option><option value="tiktok">TikTok</option></select></label></div>
        <div style="display:flex;gap:8px;margin-top:10px"><button class="primary" type="button" onclick="saveShortEdit(${job.id})">↻ Renderizar alterações</button><button class="ghost" type="button" onclick="toggleShortEditor(${job.id})">Cancelar</button></div>
      </div>`:''}
      <div class="approval-status" hidden></div>
    </div>
  </article>`;
}
function openPublishDrawer(id,scheduled){const card=document.querySelector(`[data-approval-job="${id}"]`),box=card?.querySelector('.publish-drawer');if(!box)return;box.hidden=false;box.dataset.scheduled=scheduled?'1':'0';box.querySelector('.publish-drawer-title').textContent=scheduled?'Agendar publicação':'Publicar corte';const sched=box.querySelector('.approval-schedule');if(sched)sched.hidden=!scheduled;const confirm=box.querySelector('.publish-confirm');if(confirm)confirm.textContent=scheduled?'🕒 Agendar':'▶ Publicar agora';if(scheduled){initApprovalCalendar(id);openApprovalCalendar(id)}}
function closePublishDrawer(id){const box=document.querySelector(`[data-approval-job="${id}"] .publish-drawer`);if(box)box.hidden=true}
function confirmPlatformPublish(id){const card=document.querySelector(`[data-approval-job="${id}"]`),box=card?.querySelector('.publish-drawer');if(!box)return;const platforms=[];if(box.querySelector('.platform-youtube')?.checked)platforms.push('youtube');if(box.querySelector('.platform-instagram')?.checked)platforms.push('instagram');if(box.querySelector('.platform-tiktok')?.checked)platforms.push('tiktok');if(!platforms.length){toast('Selecione ao menos uma plataforma');return}publishSelectedPlatforms(id,platforms,box.dataset.scheduled==='1')}
function downloadCut(id){const a=document.createElement('a');a.href=`${API}/api/jobs/${id}/download`;a.rel='noopener';document.body.appendChild(a);a.click();a.remove();toast('Download iniciado ⬇')}
function toggleShortEditor(id){
  const card=document.querySelector(`[data-approval-job="${id}"]`), box=card?.querySelector('.short-editor');if(!box)return;
  const opening=box.hidden;box.hidden=!box.hidden;if(opening){const job=jobsById[String(id)]||{};const seg=box.querySelector('.caption-segments');const subs=job.subtitles||[];seg.innerHTML=subs.length?subs.map((x,i)=>`<div class="caption-segment"><div class="caption-time">${fmtTime(Math.max(0,(+x.start||0)-(+job.start_seconds||0)))} – ${fmtTime(Math.max(0,(+x.end||0)-(+job.start_seconds||0)))}</div><textarea class="caption-line" data-index="${i}" rows="2">${escapeHtml(x.text||'')}</textarea></div>`).join(''):'<div class="caption-empty">Nenhuma legenda automática encontrada para este trecho.</div>';box.querySelector('.short-layout').value=job.layout_mode||'auto';box.querySelector('.short-crop').value=Math.round((job.crop_x??0.5)*100);box.querySelector('.caption-preset').value=job.caption_preset||'clean';box.querySelector('.safe-zone').value=job.safe_zone||'all';}
}
async function saveShortEdit(id){
  const card=document.querySelector(`[data-approval-job="${id}"]`), box=card?.querySelector('.short-editor');if(!box)return;
  const btn=box.querySelector('.primary');btn.disabled=true;btn.textContent='⏳ Renderizando…';
  try{const lines=[...box.querySelectorAll('.caption-line')].map(x=>x.value.trim());await queuedApi(`/api/jobs/${id}/edit`,{method:'PATCH',body:JSON.stringify({subtitle_lines:lines,layout_mode:box.querySelector('.short-layout').value,crop_x:+box.querySelector('.short-crop').value/100,crop_zoom:Number($('#cropZoom')?.value||100)/100,caption_preset:box.querySelector('.caption-preset').value,safe_zone:box.querySelector('.safe-zone').value})});toast('Short atualizado ✂');await loadJobs();}
  catch(e){console.error(e);toast(e?.message||'Não consegui atualizar o Short')}finally{btn.disabled=false;btn.textContent='↻ Renderizar alterações'}
}
async function loadJobs(){
  const list=$('#jobList');
  if(!list)return;
  list.innerHTML='<div class="empty panel">Carregando fila de aprovações…</div>';
  try{
    const jobs=await api('/api/jobs');
    if(!Array.isArray(jobs))throw new Error('A API retornou um formato inesperado para a fila.');
    jobsById=Object.fromEntries(jobs.map(j=>[String(j.id),j]));
    const pendingJobs=jobs.filter(j=>String(j.status)==='Pronto para aprovação');
    $('#approvalBadge').textContent=pendingJobs.length;
    $('#waitingMetric').textContent=pendingJobs.length;
    list.innerHTML=pendingJobs.length?pendingJobs.map(approvalCard).join(''):'<div class="empty panel">Nenhum corte aguardando aprovação.</div>';
    $$('.approval-card').forEach(card=>{const id=card.dataset.approvalJob;initApprovalCalendar(id)});
  }catch(e){
    console.error('Falha ao carregar fila de aprovações:',e);
    $('#approvalBadge').textContent='!';
    list.innerHTML='<div class="empty panel approval-load-error"><b>Não consegui carregar a fila.</b><p id="approvalLoadDetail"></p><button id="retryApprovalLoad" type="button" class="ghost">↻ Tentar novamente</button></div>';
    const detail=$('#approvalLoadDetail');
    if(detail)detail.textContent=e.status?('HTTP '+e.status+' · '+e.message):(e.message||'Falha de conexão com o backend.');
    $('#retryApprovalLoad')?.addEventListener('click',loadJobs,{once:true});
  }
}
function fmtTime(sec){sec=Math.max(0,Math.floor(Number(sec)||0));const m=Math.floor(sec/60),s=sec%60;return `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`}
function approvalPayload(id,scheduled=false){
  const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return null;
  const title=card.querySelector('.approval-title').value.trim();if(!title){toast('Digite um título para o YouTube');return null}
  let publishAt=null;
  if(scheduled){const date=card.querySelector('.approval-date').value,time=card.querySelector('.approval-time').value;if(!date||!time){toast('Escolha a data e a hora');return null}const d=new Date(`${date}T${time}:00`);if(Number.isNaN(d.getTime())||d<=new Date()){toast('Escolha uma data e hora futuras');return null}publishAt=d.toISOString()}
  return {title,description:card.querySelector('.approval-description').value,privacy_status:card.querySelector('.approval-privacy').value,publish_at:publishAt,made_for_kids:card.querySelector('.approval-kids').checked};
}
window.saveApprovalDraft=async id=>{
  const payload=approvalPayload(id,false);if(!payload)return;
  const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return;
  const button=card.querySelector('.approval-save-draft');const status=card.querySelector('.approval-status');
  button.disabled=true;status.hidden=false;status.classList.remove('error');status.textContent='Salvando rascunho…';
  try{
    const job=await api(`/api/jobs/${id}/approval-draft`,{method:'PATCH',body:JSON.stringify(payload)});
    jobsById[String(id)]=job;status.textContent='Rascunho salvo. Nenhuma publicação realizada.';toast('Rascunho salvo ✓');
  }catch(e){status.classList.add('error');status.textContent=e.message||'Não consegui salvar o rascunho.';}
  finally{button.disabled=false;}
};
function setApprovalBusy(id,msg){const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return null;card.querySelectorAll('button,input,textarea,select').forEach(x=>x.disabled=true);const s=card.querySelector('.approval-status');s.hidden=false;s.classList.remove('error');s.textContent=msg;return card}
async function restoreApproval(id){try{await api(`/api/jobs/${id}/restore-approval`,{method:'POST'})}catch(e){console.error('Falha ao restaurar aprovação',e)}}
window.approveOnly=async id=>{setApprovalBusy(id,'Aprovando…');try{await api(`/api/jobs/${id}/approve`,{method:'POST'});toast('Corte aprovado ✓');await loadJobs()}catch(e){toast('Não consegui aprovar');await loadJobs()}};
window.toggleApprovalSchedule=id=>{const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return;const box=card.querySelector('.approval-schedule');box.hidden=!box.hidden;if(!box.hidden){initApprovalCalendar(id);openApprovalCalendar(id)}};
function ymd(d){return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`}
function initApprovalCalendar(id){const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return;const cal=card.querySelector('.approval-calendar');if(!cal)return;const now=new Date();if(!cal.dataset.year){cal.dataset.year=now.getFullYear();cal.dataset.month=now.getMonth()}renderApprovalCalendar(id)}
window.toggleApprovalCalendar=id=>{const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return;const cal=card.querySelector('.approval-calendar');if(!cal)return;cal.hidden=!cal.hidden;if(!cal.hidden)renderApprovalCalendar(id)};
function openApprovalCalendar(id){const card=document.querySelector(`[data-approval-job="${id}"]`);const cal=card?.querySelector('.approval-calendar');if(!cal)return;cal.hidden=false;renderApprovalCalendar(id)}
window.shiftApprovalMonth=(id,delta)=>{const card=document.querySelector(`[data-approval-job="${id}"]`);const cal=card?.querySelector('.approval-calendar');if(!cal)return;let y=+cal.dataset.year,m=+cal.dataset.month+delta;if(m<0){m=11;y--}if(m>11){m=0;y++}const now=new Date();const firstAllowed=new Date(now.getFullYear(),now.getMonth(),1);if(new Date(y,m,1)<firstAllowed){y=now.getFullYear();m=now.getMonth()}cal.dataset.year=y;cal.dataset.month=m;renderApprovalCalendar(id)};
window.pickApprovalDate=(id,date)=>{const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return;card.querySelector('.approval-date').value=date;const [y,m,d]=date.split('-');card.querySelector('.calendar-trigger-text').textContent=`${d}/${m}/${y}`;card.querySelector('.approval-calendar').hidden=true;renderApprovalCalendar(id)};
function renderApprovalCalendar(id){const card=document.querySelector(`[data-approval-job="${id}"]`);const cal=card?.querySelector('.approval-calendar');if(!cal)return;const year=+cal.dataset.year,month=+cal.dataset.month;const names=['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];cal.querySelector('.calendar-month').textContent=`${names[month]} ${year}`;const first=new Date(year,month,1).getDay(),days=new Date(year,month+1,0).getDate(),today=new Date();today.setHours(0,0,0,0);const selected=card.querySelector('.approval-date').value;let html='';for(let i=0;i<first;i++)html+='<span class="calendar-empty"></span>';for(let day=1;day<=days;day++){const d=new Date(year,month,day);const value=ymd(d),disabled=d<today,sel=value===selected;html+=`<button type="button" class="calendar-day${sel?' selected':''}${disabled?' disabled':''}" ${disabled?'disabled':''} onclick="pickApprovalDate(${id},'${value}')">${day}</button>`}cal.querySelector('.calendar-days').innerHTML=html}

async function publishSelectedPlatforms(id,platforms,scheduled){
  const payload=approvalPayload(id,scheduled);if(!payload)return;if(scheduled&&platforms.some(x=>x!=='youtube')){toast('Agendamento beta: somente YouTube. Reels e TikTok publicam imediatamente.');return}
  const card=setApprovalBusy(id,scheduled?'Aprovando e agendando…':'Publicando nas plataformas…');
  try{await api(`/api/jobs/${id}/approve`,{method:'POST'});const out=await api(`/api/publications/${id}/multi-publish`,{method:'POST',body:JSON.stringify({...payload,platforms,tiktok_privacy:'SELF_ONLY'})});const ok=Object.entries(out.results||{}).filter(([,v])=>v.ok).map(([k])=>k);const fail=Object.entries(out.results||{}).filter(([,v])=>!v.ok);if(ok.length)toast(`Publicado: ${ok.join(', ')} ✓`);if(fail.length){const msg=fail.map(([k,v])=>`${k}: ${v.error}`).join(' · ');if(card){const st=card.querySelector('.approval-status');st.hidden=false;st.classList.add('error');st.textContent=msg}if(!ok.length)await restoreApproval(id)}await loadJobs();await loadPublications()}catch(e){console.error(e);await restoreApproval(id);toast(e?.message||'Não consegui publicar')}
}
async function approveThenPublish(id,scheduled){const payload=approvalPayload(id,scheduled);if(!payload)return;const card=setApprovalBusy(id,scheduled?'Aprovando e agendando no YouTube…':'Aprovando e publicando no YouTube…');try{await api(`/api/jobs/${id}/approve`,{method:'POST'});await api(`/api/publications/${id}/publish`,{method:'POST',body:JSON.stringify(payload)});toast(scheduled?'Aprovado e agendado ✓':'Aprovado e publicado ✓');await loadJobs();await loadPublications()}catch(e){console.error(e);await restoreApproval(id);if(card){const s=card.querySelector('.approval-status');s.classList.add('error');s.textContent=`Não consegui concluir: ${String(e.message||'erro').slice(0,200)}`}toast('Não consegui concluir a publicação');await loadJobs()}}
window.approveAndPublish=id=>approveThenPublish(id,false);
window.confirmApproveSchedule=id=>approveThenPublish(id,true);
window.reject=async id=>{await api(`/api/jobs/${id}/reject`,{method:'POST'});toast('Corte descartado');loadJobs()};

function renderPublicationHistory(job){
  const p=job.publication||{};
  const scheduled=job.status==='Agendado';
  const dateValue=scheduled?p.publish_at:p.uploaded_at;
  const when=dateValue?new Date(dateValue).toLocaleString('pt-BR'):'—';
  const kind=job.type==='Short'?'SHORT · 9:16':'VÍDEO · 16:9';
  return `<article class="publication-history-card panel"><div class="history-thumb">${job.preview_url&&job.media_available!==false?`<video controls preload="metadata" src="${API}${job.preview_url}"></video>`:''}</div><div class="history-copy">${job.media_protected&&(job.publication?.youtube_id||job.publications?.youtube?.id)?`<button class="ghost" onclick="refreshStoragePublication(${job.id})">Conferir YouTube</button>`:''}<div class="history-badges"><small>${scheduled?'AGENDADO':'PUBLICADO'}</small><small class="format-history">${kind}</small></div><h3>${escapeHtml(p.title||job.title)}</h3><span>${scheduled?'Publicação agendada para':'Publicado em'} ${escapeHtml(when)}</span></div><div class="history-status"><b>${escapeHtml(job.status)}</b>${p.youtube_url?`<a href="${p.youtube_url}" target="_blank" rel="noreferrer">Abrir no YouTube ↗</a>`:''}</div></article>`;
}
async function loadPublications(){
  if(!$('#publicationHistory'))return;
  try{const data=await api('/api/publications');$('#publishedCount').textContent=data.history.length;$('#publicationHistory').innerHTML=data.history.length?data.history.map(renderPublicationHistory).join(''):'<div class="empty panel">Nenhuma publicação ainda.</div>'}catch(e){console.error(e);$('#publicationHistory').innerHTML='<div class="empty panel">Não consegui carregar o histórico. Confira o backend.</div>'}
}
$('#refreshPublications')?.addEventListener('click',loadPublications);

$('#autoUploadBtn')?.addEventListener('click',()=>$('#autoUploadFile')?.click());
$('#autoUploadFile')?.addEventListener('change',async e=>{
  const file=e.target.files?.[0],id=$('#sourceVideo').value;if(!file)return;
  if(!id){toast('Escolha primeiro o vídeo de origem no YouTube');e.target.value='';return}
  const btn=$('#autoUploadBtn'),status=$('#autoUploadStatus');btn.disabled=true;btn.textContent='⏳ Enviando vídeo…';
  if(status){status.hidden=false;status.className='create-status';status.textContent='Enviando o arquivo original para a análise automática…'}
  try{await uploadSourceFileForVideo(file,id);if(status){status.className='create-status ok';status.textContent=`Arquivo pronto para análise automática: ${file.name}`}setCreateState('ok','Arquivo enviado como fallback deste vídeo. Agora clique em “Analisar e criar cortes”.');toast('Vídeo enviado para a IA ✂')}
  catch(err){console.error(err);if(status){status.className='create-status error';status.textContent=`Não consegui enviar o vídeo. ${String(err.message||'').slice(0,180)}`}toast('Erro ao enviar o vídeo')}
  finally{btn.disabled=false;btn.textContent='↑ Enviar arquivo para a IA'}
});


$('#dashboardYoutubeBtn')?.addEventListener('click',()=>{if(youtubeConnected)showView('videos');else connect()});
$$('.future-platform').forEach(btn=>btn.addEventListener('click',()=>toast(`${btn.dataset.platform}: conexão entra na próxima etapa ✨`)));

$('#saveSettings')?.addEventListener('click',e=>{e.preventDefault();localStorage.setItem('cpm-tone',$('#tone').value);localStorage.setItem('cpm-auto-monitor',$('#autoMonitor')?.checked?'1':'0');toast('Preferências salvas')});
$('#userButton')?.addEventListener('click',()=>$('#userMenu').classList.toggle('open'));
document.addEventListener('click',e=>{if(!e.target.closest('.user-account')){$('#userMenu')?.classList.remove('open');$('#userButton')?.setAttribute('aria-expanded','false')}});
$('#logoutBtn')?.addEventListener('click',async()=>{try{await api('/auth/logout',{method:'POST'});}finally{location.href='home.html?logout=1'}});
function escapeHtml(s=''){return String(s).replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]))}function formatDate(d){if(!d)return'';return new Date(d).toLocaleDateString('pt-BR',{day:'2-digit',month:'short',year:'numeric'})}
init();

// v7 — Editor guiado integrado ao painel da direita
let cutMode='guided', guidedTotal=0, guidedSource=null, guidedFormat='short', selectionPreviewing=false, ytGuidedPlayer=null, ytGuidedReady=false, ytPreviewTimer=null, guidedPreviewWindow=null, guidedSuggestions=[], guidedActiveSuggestion=null;
let manualSourceId=null, manualClipQueue=[], manualEditingIndex=null, manualActiveClipIndex=null, manualSourceName='';
let editorGeneratedSubtitles=[];
function parseClock(v){const p=String(v).trim().split(':').map(Number);if(p.some(Number.isNaN))return null;if(p.length===2)return p[0]*60+p[1];if(p.length===3)return p[0]*3600+p[1]*60+p[2];return Number(v)}
function clock(sec){sec=Math.max(0,Math.floor(Number(sec)||0));const h=Math.floor(sec/3600),m=Math.floor((sec%3600)/60),ss=sec%60;return h?`${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(ss).padStart(2,'0')}`:`${String(m).padStart(2,'0')}:${String(ss).padStart(2,'0')}`}
let timelineDragMode=null,timelineDragPointer=null;
function timelineValueAt(clientX){const track=$('#manualTimelineTrack');if(!track||!guidedTotal)return 0;const r=track.getBoundingClientRect();return Math.max(0,Math.min(guidedTotal,((clientX-r.left)/r.width)*guidedTotal))}
function updateManualTimeline(){const track=$('#manualTimelineTrack');if(!track||!guidedTotal)return;const a=(+$('#guidedStart').value||0)/guidedTotal*100,b=(+$('#guidedEnd').value||0)/guidedTotal*100,t=Math.max(0,Math.min(100,guidedCurrentTime()/guidedTotal*100));const sel=$('#timelineSelection'),play=$('#timelinePlayhead'),startHandle=$('#timelineStartHandle'),endHandle=$('#timelineEndHandle');if(sel){sel.style.left=`${a}%`;sel.style.width=`${Math.max(0,b-a)}%`}if(startHandle){startHandle.style.left=`${a}%`;startHandle.setAttribute('aria-valuenow',String(Math.round(+$('#guidedStart').value)));startHandle.setAttribute('aria-valuemax',String(Math.round(guidedTotal)))}if(endHandle){endHandle.style.left=`${b}%`;endHandle.setAttribute('aria-valuenow',String(Math.round(+$('#guidedEnd').value)));endHandle.setAttribute('aria-valuemax',String(Math.round(guidedTotal)))}if(play)play.style.left=`${t}%`;const read=$('#timelineReadout');if(read)read.textContent=`${clock(guidedCurrentTime())} / ${clock(guidedTotal)}`;const end=$('#timelineEndLabel');if(end)end.textContent=`${clock(guidedTotal)} · FIM`;track.setAttribute('aria-valuemax',String(Math.round(guidedTotal)));track.setAttribute('aria-valuenow',String(Math.round(guidedCurrentTime())))}
function setTimelineBoundary(which,seconds){if(manualEditingIndex===null){manualActiveClipIndex=null;editorGeneratedSubtitles=[]}const minGap=Math.min(0.5,Math.max(0.1,guidedTotal/1000));if(which==='start'){$('#guidedStart').value=Math.max(0,Math.min(+$('#guidedEnd').value-minGap,seconds));}else{$('#guidedEnd').value=Math.max(+$('#guidedStart').value+minGap,Math.min(guidedTotal,seconds));}syncGuided();if(which==='start')seekGuidedPreview(+$('#guidedStart').value,false);else seekGuidedPreview(+$('#guidedEnd').value,false)}
$('#manualTimelineTrack')?.addEventListener('pointerdown',e=>{if(!guidedTotal)return;const track=e.currentTarget,handle=e.target.closest('[data-timeline-handle]'),t=timelineValueAt(e.clientX),a=+$('#guidedStart').value,b=+$('#guidedEnd').value;if(handle){timelineDragMode=handle.dataset.timelineHandle;}else if(t<a){timelineDragMode='start';setTimelineBoundary('start',t)}else if(t>b){timelineDragMode='end';setTimelineBoundary('end',t)}else{timelineDragMode='playhead';seekGuidedPreview(t,false);updateManualTimeline();}timelineDragPointer=e.pointerId;try{track.setPointerCapture(e.pointerId)}catch{}if(timelineDragMode!=='playhead')e.preventDefault()});
$('#manualTimelineTrack')?.addEventListener('pointermove',e=>{if(!timelineDragMode||timelineDragMode==='playhead'||(timelineDragPointer!==null&&e.pointerId!==timelineDragPointer))return;setTimelineBoundary(timelineDragMode,timelineValueAt(e.clientX));e.preventDefault()});
function endTimelineDrag(e){if(timelineDragPointer!==null&&e.pointerId!==timelineDragPointer)return;timelineDragMode=null;timelineDragPointer=null}
$('#manualTimelineTrack')?.addEventListener('pointerup',endTimelineDrag);
$('#manualTimelineTrack')?.addEventListener('pointercancel',endTimelineDrag);
$('#manualTimelineTrack')?.addEventListener('keydown',e=>{const handle=e.target.closest('[data-timeline-handle]');if(!guidedTotal||!handle||!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();const which=handle.dataset.timelineHandle,current=which==='start'?+$('#guidedStart').value:+$('#guidedEnd').value,step=e.shiftKey?5:1;let next=current;if(e.key==='ArrowLeft')next-=step;if(e.key==='ArrowRight')next+=step;if(e.key==='Home')next=0;if(e.key==='End')next=guidedTotal;setTimelineBoundary(which,next)});
function syncGuided(fromText=false){if(!guidedTotal)return;let a=fromText?parseClock($('#guidedStartText').value):+$('#guidedStart').value;let b=fromText?parseClock($('#guidedEndText').value):+$('#guidedEnd').value;if(a==null||b==null)return;a=Math.max(0,Math.min(a,guidedTotal-1));const maxLen=guidedFormat==='short'?180:600;b=Math.max(a+1,Math.min(b,guidedTotal,a+maxLen));$('#guidedStart').value=a;$('#guidedEnd').value=b;$('#guidedStartText').value=clock(a);$('#guidedEndText').value=clock(b);$('#guidedDuration').textContent=`${Math.round(b-a)}s`;updateManualTimeline();}
function cropLabel(v){const p=Math.max(0,Math.min(100,((Number(v)||50)-8)/84*100));return p<33?'Esquerda':p>67?'Direita':'Centro'}
function getCropGeometry(){
 const stage=$('#editorStage'),video=$('#guidedVideo');if(!stage||!video)return null;
 const sw=stage.clientWidth,sh=stage.clientHeight;if(!sw||!sh)return null;
 const vw=video.videoWidth||16,vh=video.videoHeight||9,scale=Math.min(sw/vw,sh/vh);
 const renderW=vw*scale,renderH=vh*scale,originX=(sw-renderW)/2,originY=(sh-renderH)/2;
 const ratio=({short:9/16,horizontal:16/9,square:1,portrait:4/5})[guidedFormat]||9/16;
 let baseW=renderW,baseH=renderH;
 if(guidedFormat!=='horizontal'){if(vw/vh>ratio){baseH=renderH;baseW=renderH*ratio}else{baseW=renderW;baseH=Math.min(renderH,renderW/ratio)}}
 const zoom=Math.max(1,Math.min(2.5,Number($('#cropZoom')?.value||100)/100));
 const cropW=baseW/zoom,cropH=baseH/zoom;
 const maxShiftX=Math.max(0,renderW-cropW),maxShiftY=Math.max(0,renderH-cropH);
 const value=Math.max(8,Math.min(92,Number($('#cropX')?.value??50))),progress=(value-8)/84;
 return {originX,originY,renderW,renderH,cropW,cropH,maxShift:maxShiftX,maxShiftY,left:originX+maxShiftX*progress,top:originY+maxShiftY/2,zoom};
}
function updateCrop(){
 const w=$('#cropWindow');if(!w)return;const g=getCropGeometry();if(!g)return;
 const labels={short:'9:16',horizontal:'16:9',square:'1:1',portrait:'4:5'};
 w.classList.toggle('horizontal',guidedFormat==='horizontal');
 w.style.left=g.left+'px';w.style.top=g.top+'px';w.style.width=g.cropW+'px';w.style.height=g.cropH+'px';w.style.bottom='auto';
 w.setAttribute('aria-valuenow',String(Math.round(Number($('#cropX')?.value||50))));w.querySelector('span').textContent=labels[guidedFormat]||'9:16';
 const slider=$('#cropX'),help=$('#cropPositionHelp'),readout=$('#cropPositionLabel'),movable=g.maxShift>1&&guidedFormat!=='horizontal';
 if(slider)slider.disabled=!movable;
 if(help)help.textContent=movable?'Arraste a moldura para os lados. Use o zoom para aproximar e liberar mais área de enquadramento.':'Aumente o zoom para liberar espaço e mover a moldura para os lados.';
 if(readout)readout.textContent=guidedFormat==='horizontal'?'Quadro completo':movable?cropLabel(Number(slider.value)):'Centro';
 const zoomValue=$('#cropZoomValue');if(zoomValue)zoomValue.textContent=Math.round(g.zoom*100)+'%';
}
function setInlineLoading(message,{busy=false,error=false}={}){const box=$('#inlineLoading');if(!box)return;box.hidden=false;box.classList.toggle('busy',busy);box.classList.toggle('error',error);const copy=box.querySelector('.loading-copy');if(copy)copy.textContent=message;else box.textContent=message;}
function setCropFromClientX(clientX){
 const g=getCropGeometry(),slider=$('#cropX');if(!g||!slider||g.maxShift<=1)return;
 const sr=$('#editorStage').getBoundingClientRect(),desiredLeft=clientX-sr.left-g.cropW/2;
 const offset=Math.max(0,Math.min(g.maxShift,desiredLeft-g.originX));
 slider.value=String(Math.round(8+(offset/g.maxShift)*84));updateCrop();
}
let cropDragging=false;
function beginCropDrag(e){const g=getCropGeometry();if(!g||g.maxShift<=1)return;cropDragging=true;const w=$('#cropWindow');w.classList.add('dragging');try{w.setPointerCapture(e.pointerId)}catch{}setCropFromClientX(e.clientX);e.preventDefault();}
function moveCropDrag(e){if(!cropDragging)return;setCropFromClientX(e.clientX);e.preventDefault();}
function endCropDrag(e){if(!cropDragging)return;cropDragging=false;const w=$('#cropWindow');w?.classList.remove('dragging');try{w?.releasePointerCapture(e.pointerId)}catch{}}

function setFormat(format){const allowed=['short','horizontal','square','portrait'];guidedFormat=allowed.includes(format)?format:'short';const labels={short:'9:16',horizontal:'16:9',square:'1:1',portrait:'4:5'};const help={short:'Vertical para Shorts e Reels. Arraste a moldura para escolher o enquadramento.',horizontal:'Horizontal para YouTube e desktop. O quadro completo é mantido.',square:'Quadrado para publicações no feed.',portrait:'Vertical 4:5 para posts do Instagram.'};$$('[data-format]').forEach(b=>b.classList.toggle('active',b.dataset.format===guidedFormat));if($('#formatBadge'))$('#formatBadge').textContent=labels[guidedFormat];if($('#formatHelp'))$('#formatHelp').textContent=help[guidedFormat];if($('#cropControls'))$('#cropControls').hidden=guidedFormat==='horizontal';if($('#generateGuided'))$('#generateGuided').textContent='＋ Adicionar trecho à lista';updateCrop();}
async function resetSourceToYoutube(){const id=$('#sourceVideo').value;if(!id)return;try{await api(`/api/editor/source/${encodeURIComponent(id)}/use-youtube`,{method:'POST'});hideSourceUpload();const badge=$('#sourceOriginBadge');if(badge){badge.hidden=true;badge.textContent=''}const autoStatus=$('#autoUploadStatus');if(autoStatus){autoStatus.hidden=true;autoStatus.textContent=''}setCreateState('', '');toast('Fonte redefinida para YouTube');if(cutMode==='guided')prepareInlineEditor();}catch(e){console.error(e);toast('Não consegui redefinir a fonte')}}
function useEditorUpload(source) {
  if (manualSourceId !== source.video_id) {
    manualClipQueue = [];
    manualEditingIndex = null;
    manualActiveClipIndex = null;
  }
  manualSourceId = source.video_id;
  manualSourceName = source.filename || 'Vídeo original';
  applyGuidedSource(source);
  document.querySelector('.studio-grid-revised')?.classList.toggle('source-loaded', studioSource === 'file');
  renderManualClipQueue();
}
function hideSourceUpload(){const box=$('#sourceUploadFallback');if(box){box.hidden=true;box.classList.remove('error')}const input=$('#sourceUploadFile');if(input)input.value='';}
function showSourceUpload(message){const box=$('#sourceUploadFallback');if(!box)return;box.classList.add('error');box.hidden=false;const copy=$('#sourceUploadMessage');if(copy)copy.textContent=message||'Envie o arquivo original correspondente ao vídeo para editar e exportar.';}
async function uploadSourceFileForVideo(file,videoId){
  if(!file||!videoId)throw new Error('Escolha um vídeo do YouTube e um arquivo para enviar.');
  const form=new FormData();form.append('file',file);
  const r=await fetch(API+`/api/editor/source/${encodeURIComponent(videoId)}/upload`,{method:'POST',credentials:'include',body:form});
  const raw=await r.text();let data=null;try{data=JSON.parse(raw)}catch{}
  if(!r.ok){const detail=data?.detail;throw new Error((detail&&typeof detail==='object'?detail.message:detail)||raw||'Falha no envio do vídeo')}
  return data;
}
function ensureYouTubeIframeApi(){
  if(window.YT&&window.YT.Player)return Promise.resolve();
  if(window.__cpmYtApiPromise)return window.__cpmYtApiPromise;
  window.__cpmYtApiPromise=new Promise((resolve,reject)=>{
    const prev=window.onYouTubeIframeAPIReady;
    window.onYouTubeIframeAPIReady=()=>{try{prev?.()}catch{}resolve()};
    if(!document.querySelector('script[data-cpm-yt-api]')){
      const tag=document.createElement('script');tag.src='https://www.youtube.com/iframe_api';tag.dataset.cpmYtApi='1';tag.onerror=()=>reject(new Error('Não consegui carregar o player do YouTube'));document.head.appendChild(tag);
    }
    setTimeout(() => {
      if (window.YT?.Player) resolve();
      else reject(new Error('O player do YouTube demorou a responder.'));
    }, 8000);
  });
  return window.__cpmYtApiPromise;
}
function guidedYoutubeId(){return guidedSource?.video_id||$('#sourceVideo')?.value||''}
function showYoutubeEmbedFallback(show=false){const a=$('#guidedYoutubeFallback');if(!a)return;a.hidden=!show;if(show){a.href=`https://www.youtube.com/watch?v=${encodeURIComponent(guidedYoutubeId())}`;}}
async function mountGuidedYoutubePlayer(src){
  const wrap=$('#guidedYoutubeWrap'), video=$('#guidedVideo');if(!wrap)return;
  video.pause();video.removeAttribute('src');video.load();video.hidden=true;wrap.hidden=false;showYoutubeEmbedFallback(false);ytGuidedReady=false;
  try{
    await ensureYouTubeIframeApi();
    if (guidedSource !== src || cutMode !== 'guided') return;
    ytGuidedPlayer?.destroy?.();
    $('#guidedYoutubePlayer')?.remove();
    const host = document.createElement('div');
    host.id = 'guidedYoutubePlayer';
    host.style.cssText = 'width:100%;height:100%';
    wrap.prepend(host);
    const updateDuration = event => {
      if (guidedSource !== src || guidedTotal > 0) return;
      const duration = Number(event.target.getDuration());
      if (Number.isFinite(duration) && duration > 0) {
        setGuidedDuration(duration);
        syncGuided();
      }
    };
    ytGuidedPlayer = new YT.Player(host, {
      width: '100%', height: '100%', videoId: src.video_id,
      playerVars: {playsinline: 1, rel: 0, origin: location.origin},
      events: {
        onReady: event => {
          if (guidedSource !== src) return;
          ytGuidedReady = true;
          showYoutubeEmbedFallback(false);
          updateDuration(event);
        },
        onStateChange: updateDuration,
        onError: () => {
          if (guidedSource !== src) return;
          ytGuidedReady = false;
          showYoutubeEmbedFallback(true);
        }
      }
    });
  } catch (error) {
    if (guidedSource === src) showYoutubeEmbedFallback(true);
  }
}
function guidedCurrentTime(){
  if(guidedSource?.source_mode==='youtube_link'&&ytGuidedReady&&ytGuidedPlayer?.getCurrentTime)return Number(ytGuidedPlayer.getCurrentTime()||0);
  const v=$('#guidedVideo');return Number(v?.currentTime||0)+Number(v?.dataset?.previewOffset||0);
}
function seekGuidedPreview(seconds, play=false){
  const t=Math.max(0,Number(seconds)||0);
  if(guidedSource?.source_mode==='youtube_link'){
    if(ytGuidedReady&&ytGuidedPlayer?.seekTo){ytGuidedPlayer.seekTo(t,true);if(play)ytGuidedPlayer.playVideo?.();else ytGuidedPlayer.pauseVideo?.();}
  }else{const v=$('#guidedVideo');if(v){const off=Number(v.dataset?.previewOffset||0);v.currentTime=Math.max(0,t-off);if(play)v.play();else v.pause();}}
}
function stopGuidedPreviewTimer(){if(ytPreviewTimer){clearInterval(ytPreviewTimer);ytPreviewTimer=null}}
function setGuidedDuration(value) {
  guidedTotal = Math.max(0, Number(value) || 0);
  const start = $('#guidedStart'), end = $('#guidedEnd');
  start.max = end.max = guidedTotal;
  start.value = 0;
  end.value = Math.min(45, guidedTotal);
  if (!guidedTotal) {
    $('#guidedStartText').value = $('#guidedEndText').value = '00:00';
    $('#guidedDuration').textContent = '—';
  }
}
function applyGuidedSource(src) {
  if (src.source_mode === 'youtube_link') {
    if (manualSourceId) {
      manualClipQueue = [];
      manualEditingIndex = manualActiveClipIndex = null;
    }
    manualSourceId = null;
    renderManualClipQueue();
  }
  guidedSource = src;
  setGuidedDuration(src.duration_seconds);
  const video=$('#guidedVideo'),wrap=$('#guidedYoutubeWrap');
  if(src.source_mode==='youtube_link'){
    mountGuidedYoutubePlayer(src);$('#previewSelection').textContent='▶ Ver trecho no YouTube';
  }else{
    stopGuidedPreviewTimer();if(ytGuidedPlayer?.destroy){try{ytGuidedPlayer.destroy()}catch{}}ytGuidedPlayer=null;ytGuidedReady=false;
    if(wrap)wrap.hidden=true;video.hidden=false;video.src=API+src.source_url;$('#previewSelection').textContent='▶ Ver trecho selecionado';
  }
  $('#cropX').value=50;syncGuided();updateCrop();updateManualTimeline();hideSourceUpload();if($('#editorPreviewFileName'))$('#editorPreviewFileName').textContent=src.title||src.filename||manualSourceName||'Vídeo carregado';const localPreviewButton=$('#loadLocalPreview');if(localPreviewButton)localPreviewButton.hidden=src.source_mode!=='youtube_link';const aiPreviewMoments=$('#aiPreviewMoments');if(aiPreviewMoments)aiPreviewMoments.hidden=true;const guidedSuggestions=$('#guidedSuggestions');if(guidedSuggestions)guidedSuggestions.innerHTML='';const generateSuggested=$('#generateSuggested');if(generateSuggested)generateSuggested.hidden=true;
  const loading=$('#inlineLoading');if(loading){loading.hidden=true;loading.classList.remove('busy','error')}
  const badge=$('#sourceOriginBadge');if(badge){badge.hidden=false;badge.textContent=src.source_mode==='upload'?'Fonte: arquivo enviado':'Fonte: player do seu canal · associe o original para exportar'}
  $('#inlineEditorBody').hidden=false;
}
let editorSourceRequestSequence=0;
async function prepareInlineEditor(){
 if(cutMode!=='guided'||studioSource!=='youtube')return;
 document.querySelector('.studio-grid-revised')?.classList.remove('source-loaded');
 stopGuidedPreviewTimer();
 ytGuidedPlayer?.pauseVideo?.();
 const requestId=++editorSourceRequestSequence,id=$('#sourceVideo').value;
 hideSourceUpload();
 if(!id){setInlineLoading('Escolha um vídeo de origem para começar.');$('#inlineEditorBody').hidden=true;return}
 setInlineLoading('Preparando vídeo…',{busy:true});$('#inlineEditorBody').hidden=true;
 try{
  const src=await api('/api/editor/source/'+encodeURIComponent(id));
  if(requestId!==editorSourceRequestSequence)return;
  if(src.source_mode==='upload')useEditorUpload(src);
  else applyGuidedSource(src);
  if(src.source_mode==='youtube_link')showSourceUpload('Selecione o trecho no player e envie o vídeo original para exportar.');
 }catch(e){
  if(requestId!==editorSourceRequestSequence)return;
  console.error(e);
  if(e.code==='SOURCE_UPLOAD_REQUIRED'||e.status===409){setInlineLoading('Envie o arquivo original para editar e renderizar.',{error:true});showSourceUpload(e.message);return}
  showSourceUpload('Se você tiver o arquivo original, envie-o para editar este vídeo.');
  setInlineLoading('Não consegui preparar o vídeo: '+String(e.message||'erro desconhecido').slice(0,180),{error:true});
 }
}
async function openManualUpload(selectedFiles){
 const joining=Array.isArray(selectedFiles), file=joining?null:$('#standaloneFile')?.files?.[0];
 if(joining?(selectedFiles.length<2||selectedFiles.length>5):!file){toast('Escolha vídeos MP4 ou MOV.');return}
 const displayName=joining?'Vídeos unidos.mp4':file.name;
 const requestId=++editorSourceRequestSequence,btn=$(joining?'#loadJoinedSource':'#loadManualSource'),status=$('#manualUploadStatus');
 hideSourceUpload();const staleLoading=$('#inlineLoading');if(staleLoading){staleLoading.hidden=true;staleLoading.classList.remove('busy','error')}
 btn.disabled=true;btn.textContent=joining?'Juntando vídeos…':'Enviando vídeo…';
 if(status){status.hidden=false;status.textContent=joining?'Juntando seus vídeos em uma única fonte…':'Enviando seu vídeo para o editor…';status.className='create-status'}
 try{
  const form=new FormData();if(joining)selectedFiles.forEach(f=>form.append('files',f));else form.append('file',file);
  const response=await fetch(API+(joining?'/api/sources/join':'/api/sources/upload'),{method:'POST',credentials:'include',body:form});
  const data=await response.json().catch(()=>({}));
  if(requestId!==editorSourceRequestSequence)return;
  if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:(data.detail?.message||'Não consegui enviar o vídeo.'));
  manualSourceId=data.video_id;manualSourceName=displayName;manualClipQueue=[];manualEditingIndex=null;manualActiveClipIndex=null;renderManualClipQueue();
  const src=await api('/api/editor/source/'+encodeURIComponent(manualSourceId));
  if(requestId!==editorSourceRequestSequence)return;
  if(src.source_mode!=='upload')throw new Error('O servidor não reconheceu o arquivo enviado como fonte local.');
  applyGuidedSource(src);hideSourceUpload();
  if($('#sourceUploadFallback'))$('#sourceUploadFallback').hidden=true;
  if($('#inlineLoading'))$('#inlineLoading').hidden=true;
  if($('#editorPreviewFileName'))$('#editorPreviewFileName').textContent=displayName;
  document.querySelector('.studio-grid-revised')?.classList.add('source-loaded','guided-active');
  $('#inlineGuided').hidden=false;$('#inlineEditorBody').hidden=false;$('#autoOptions').hidden=true;
  if(status){status.textContent='Vídeo carregado. Agora marque os trechos que deseja exportar.';status.className='create-status success'}
  toast('Vídeo pronto para edição ✂');
 }catch(e){
  if(requestId!==editorSourceRequestSequence)return;
  console.error(e);
  if(status){status.hidden=false;status.textContent=e.message||'Falha ao enviar o vídeo.';status.className='create-status error'}
  toast(e.message||'Não consegui abrir o vídeo');
 }finally{if(requestId===editorSourceRequestSequence){btn.disabled=false;btn.textContent=joining?'Juntar e abrir no editor':'Abrir vídeo no editor'}}
}

$('#loadManualSource')?.addEventListener('click',openManualUpload);
let joinVideoFiles=[];
function renderJoinVideoOrder(){
 const list=$('#joinVideoOrder'),button=$('#loadJoinedSource');if(!list||!button)return;
 list.replaceChildren();
 joinVideoFiles.forEach((file,index)=>{
  const li=document.createElement('li');li.append(document.createTextNode(file.name+' '));
  for(const [offset,label] of [[-1,'↑'],[1,'↓']]){
   const control=document.createElement('button');control.type='button';control.textContent=label;
   control.setAttribute('aria-label',offset<0?'Mover para cima':'Mover para baixo');
   control.disabled=index+offset<0||index+offset>=joinVideoFiles.length;
   control.addEventListener('click',()=>{[joinVideoFiles[index],joinVideoFiles[index+offset]]=[joinVideoFiles[index+offset],joinVideoFiles[index]];renderJoinVideoOrder()});
   li.append(control);
  }
  list.append(li);
 });
 button.disabled=joinVideoFiles.length<2||joinVideoFiles.length>5||joinVideoFiles.reduce((total,f)=>total+f.size,0)>150*1024*1024;
}
$('#joinVideoFiles')?.addEventListener('change',e=>{joinVideoFiles=Array.from(e.target.files||[]);renderJoinVideoOrder();if($('#loadJoinedSource')?.disabled)toast('Selecione de 2 a 5 vídeos, até 150 MB no total.');});
$('#loadJoinedSource')?.addEventListener('click',()=>openManualUpload([...joinVideoFiles]));

$('#changeManualSource')?.addEventListener('click',()=>{document.querySelector('.studio-grid-revised')?.classList.remove('source-loaded');$('#jobForm')?.scrollIntoView({behavior:'smooth',block:'center'});});

function setCutMode(mode) {
  if (!['guided', 'auto'].includes(mode)) return;
  cutMode = mode;
  const guided = mode === 'guided';
  const studio = document.querySelector('.studio-grid-revised');
  studio?.classList.remove('source-loaded');
  studio?.classList.toggle('guided-active', guided);
  $$('[data-cut-mode]').forEach(button => {
    const selected = button.dataset.cutMode === mode;
    button.classList.toggle('active', selected);
    button.setAttribute('aria-pressed', String(selected));
  });
  $('#autoOptions').hidden = guided;
  $('#openGuidedEditor').hidden = true;
  $('#inlineGuided').hidden = !guided;
  $('#modeHint').textContent = guided
    ? 'Escolha o trecho e ajuste o enquadramento.'
    : 'A IA cria os cortes automaticamente usando suas preferências.';
  if (guided && studioSource === 'youtube') prepareInlineEditor();
  if (!guided) {
    editorSourceRequestSequence++;
    stopGuidedPreviewTimer();
    ytGuidedPlayer?.pauseVideo?.();
    $('#guidedVideo')?.pause();
  }
}
$$('[data-cut-mode]').forEach(button => button.addEventListener('click', () => setCutMode(button.dataset.cutMode)));
$('#sourceVideo')?.addEventListener('change',async()=>{hideSourceUpload();const badge=$('#sourceOriginBadge');if(badge){badge.hidden=true;badge.textContent=''}const autoStatus=$('#autoUploadStatus');if(autoStatus){autoStatus.hidden=true;autoStatus.textContent=''}setCreateState('', '');if(cutMode==='guided')prepareInlineEditor()});
$('#sourceUploadBtn')?.addEventListener('click',()=>$('#sourceUploadFile')?.click());
$('#sourceUploadFile')?.addEventListener('change',async e=>{const file=e.target.files?.[0];const id=$('#sourceVideo').value;if(!file||!id)return;const btn=$('#sourceUploadBtn');btn.disabled=true;btn.textContent='⏳ Enviando vídeo…';setInlineLoading('Enviando o vídeo para preparar o editor…',{busy:true});try{const data=await uploadSourceFileForVideo(file,id);toast('Vídeo enviado. Editor pronto ✂');useEditorUpload({...data,video_id:id});}catch(err){console.error(err);setInlineLoading(`Não consegui enviar o vídeo: ${String(err.message||'erro').slice(0,180)}`,{error:true});showSourceUpload('Tente novamente com MP4, MOV, M4V, WEBM ou MKV.');}finally{btn.disabled=false;btn.textContent='↑ Enviar vídeo para continuar';}});

$('#guidedStart')?.addEventListener('input',()=>{if(manualEditingIndex===null){manualActiveClipIndex=null;editorGeneratedSubtitles=[]}syncGuided();updateEditorPreview()});$('#guidedEnd')?.addEventListener('input',()=>{if(manualEditingIndex===null){manualActiveClipIndex=null;editorGeneratedSubtitles=[]}syncGuided();updateEditorPreview()});$('#guidedStartText')?.addEventListener('change',()=>{if(manualEditingIndex===null){manualActiveClipIndex=null;editorGeneratedSubtitles=[]}syncGuided(true);updateEditorPreview()});$('#guidedEndText')?.addEventListener('change',()=>{if(manualEditingIndex===null){manualActiveClipIndex=null;editorGeneratedSubtitles=[]}syncGuided(true);updateEditorPreview()});
$('#guidedStart')?.addEventListener('change',()=>seekGuidedPreview(+$('#guidedStart').value,false));
$('#cropWindow')?.addEventListener('pointerdown',beginCropDrag);$('#cropWindow')?.addEventListener('pointermove',moveCropDrag);$('#cropWindow')?.addEventListener('pointerup',endCropDrag);$('#cropWindow')?.addEventListener('pointercancel',endCropDrag);
$('#cropWindow')?.addEventListener('keydown',e=>{const g=getCropGeometry();if(!g||g.maxShift<=1||!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();const delta=e.key==='ArrowLeft'?-2:2;$('#cropX').value=Math.max(8,Math.min(92,(+$('#cropX').value||50)+delta));updateCrop();});
$('#loadLocalPreview')?.addEventListener('click',async()=>{const id=$('#sourceVideo').value;if(!id)return toast('Escolha um vídeo');const btn=$('#loadLocalPreview');const center=guidedCurrentTime()||(+$('#guidedStart').value||0);btn.disabled=true;btn.textContent='⏳ Carregando 30s…';try{const r=await api('/api/editor/preview',{method:'POST',body:JSON.stringify({video_id:id,center_seconds:center,window_seconds:30})});guidedPreviewWindow={start:r.start_seconds,end:r.end_seconds};guidedSuggestions=[], guidedActiveSuggestion=null;$('#guidedSuggestions').innerHTML='';$('#aiPreviewMoments').hidden=false;$('#generateSuggested').hidden=true;if(ytGuidedPlayer?.pauseVideo)ytGuidedPlayer.pauseVideo();const wrap=$('#guidedYoutubeWrap'),v=$('#guidedVideo');if(wrap)wrap.hidden=true;v.hidden=false;v.src=API+r.preview_url;v.dataset.previewOffset=String(r.preview_offset||0);v.currentTime=Math.max(0,center-(r.preview_offset||0));await v.play().catch(()=>{});toast('Prévia local carregada ⚡')}catch(e){console.error(e);if(e.code==='SOURCE_UPLOAD_REQUIRED')showSourceUpload(e.message);toast(e.message||'Não consegui carregar a prévia local')}finally{btn.disabled=false;btn.textContent='⚡ Carregar prévia local de 30s'}});
$('#aiPreviewMoments')?.addEventListener('click',async()=>{if(!guidedPreviewWindow)return toast('Carregue primeiro uma prévia de 30s');const btn=$('#aiPreviewMoments');btn.disabled=true;btn.textContent='✨ Analisando estes 30s…';try{const r=await queuedApi('/api/editor/preview/suggestions',{method:'POST',body:JSON.stringify({video_id:$('#sourceVideo').value,start_seconds:guidedPreviewWindow.start,end_seconds:guidedPreviewWindow.end,quantity:3})});guidedSuggestions=r.suggestions||[];$('#guidedSuggestions').innerHTML=guidedSuggestions.map((x,i)=>`<label style="display:block;padding:10px;margin-top:8px;border:1px solid rgba(170,220,110,.22);border-radius:10px"><input type="checkbox" class="guided-suggestion-check" data-i="${i}" checked> <b>${escapeHtml(x.title)}</b> <small>${clock(x.start)}–${clock(x.end)} · IA ${x.score}/100</small><br><span>${escapeHtml(x.reason||'')}</span> <button type="button" class="ghost" style="margin-top:6px" onclick="useGuidedSuggestion(${i})">Usar este trecho</button></label>`).join('');$('#generateSuggested').hidden=!guidedSuggestions.length;toast(`${guidedSuggestions.length} sugestões encontradas ✨`)}catch(e){console.error(e);toast(e?.message||'A IA não conseguiu analisar estes 30s')}finally{btn.disabled=false;btn.textContent='✨ IA: melhores momentos destes 30s'}});
function useGuidedSuggestion(i){const x=guidedSuggestions[i];if(!x)return;guidedActiveSuggestion=x;$('#guidedStart').value=x.start;$('#guidedEnd').value=x.end;if(x.crop_x!=null)$('#cropX').value=Math.round(x.crop_x*100);syncGuided();updateCrop();seekGuidedPreview(x.start,true);toast('Trecho + enquadramento da IA aplicados ✂')}
$('#guidedStart')?.addEventListener('input',()=>{if(guidedActiveSuggestion && Math.abs(+$('#guidedStart').value-guidedActiveSuggestion.start)>1.5) guidedActiveSuggestion=null});
$('#guidedEnd')?.addEventListener('input',()=>{if(guidedActiveSuggestion && Math.abs(+$('#guidedEnd').value-guidedActiveSuggestion.end)>1.5) guidedActiveSuggestion=null});
$('#generateSuggested')?.addEventListener('click',async()=>{const selected=[...document.querySelectorAll('.guided-suggestion-check:checked')].map(el=>guidedSuggestions[+el.dataset.i]).filter(Boolean);if(!selected.length)return toast('Marque pelo menos uma sugestão');const btn=$('#generateSuggested');btn.disabled=true;btn.textContent='⏳ Gerando selecionados…';try{for(const x of selected){await queuedApi('/api/jobs/guided',{method:'POST',body:JSON.stringify({video_id:$('#sourceVideo').value,start_seconds:x.start,end_seconds:x.end,crop_x:x.crop_x??(+$('#cropX').value/100),format:'short',approval_mode:$('#approval').value,creator_box:x.creator_box||null,focus_sequence:x.focus_sequence||[],layout_mode:'auto'})});}toast(`${selected.length} Shorts criados ✂`);showView('approvals');await loadJobs()}catch(e){console.error(e);toast('Não consegui gerar todos os cortes')}finally{btn.disabled=false;btn.textContent='✂ Gerar momentos marcados'}});
$('#previewSelection')?.addEventListener('click',()=>{const start=Math.floor(+$('#guidedStart').value),end=Math.ceil(+$('#guidedEnd').value);stopGuidedPreviewTimer();seekGuidedPreview(start,true);selectionPreviewing=true;if(guidedSource?.source_mode==='youtube_link'){ytPreviewTimer=setInterval(()=>{if(!ytGuidedReady)return;const now=guidedCurrentTime();if(now>=end){ytGuidedPlayer?.pauseVideo?.();selectionPreviewing=false;stopGuidedPreviewTimer()}},250)}});
$('#markGuidedStart')?.addEventListener('click',()=>{if(!guidedTotal)return;if(manualEditingIndex===null)manualActiveClipIndex=null;const t=Math.max(0,Math.min(guidedCurrentTime(),guidedTotal-1));$('#guidedStart').value=t;$('#guidedStartText').value=clock(t);syncGuided();toast('Início marcado ✂')});
$('#markGuidedEnd')?.addEventListener('click',()=>{if(!guidedTotal)return;if(manualEditingIndex===null)manualActiveClipIndex=null;const t=Math.max(1,Math.min(guidedCurrentTime(),guidedTotal));$('#guidedEnd').value=t;$('#guidedEndText').value=clock(t);syncGuided();toast('Fim marcado ✂')});
$('#guidedVideo')?.addEventListener('timeupdate',()=>{updateManualTimeline();updateEditorPreview();if(selectionPreviewing && $('#guidedVideo').currentTime>=+$('#guidedEnd').value){$('#guidedVideo').pause();selectionPreviewing=false;}});
function renderManualClipQueue(){const list=$('#clipQueueList'),count=$('#clipQueueCount'),exportBtn=$('#exportClipQueue');if(!list)return;if(count)count.textContent=`${manualClipQueue.length} ${manualClipQueue.length===1?'trecho adicionado':'trechos adicionados'}`;if(exportBtn){exportBtn.disabled=!manualClipQueue.length||!manualSourceId;exportBtn.textContent=`Exportar ${manualClipQueue.length} ${manualClipQueue.length===1?'corte':'cortes'}`}const labels={short:'9:16',horizontal:'16:9',square:'1:1',portrait:'4:5'};list.innerHTML=manualClipQueue.length?manualClipQueue.map((c,i)=>`<article class="clip-queue-item${i===manualActiveClipIndex?' is-active':''}"><span class="clip-queue-number">${String(i+1).padStart(2,'0')}</span><div class="clip-queue-copy"><b>Trecho ${i+1}</b><small>${clock(c.start)} – ${clock(c.end)} · ${labels[c.format]||'9:16'} · ${Math.round(c.end-c.start)}s</small></div><button type="button" class="ghost clip-queue-edit" data-edit-clip="${i}">Editar</button><button type="button" class="ghost clip-queue-move" data-move-clip="${i}" data-direction="-1" aria-label="Mover trecho para cima" ${i===0?"disabled":""}>↑</button><button type="button" class="ghost clip-queue-move" data-move-clip="${i}" data-direction="1" aria-label="Mover trecho para baixo" ${i===manualClipQueue.length-1?"disabled":""}>↓</button><button type="button" class="ghost clip-queue-remove" data-remove-clip="${i}" aria-label="Remover trecho ${i+1}">×</button></article>`).join(''):'<div class="clip-queue-empty">Marque início e fim na timeline e clique em “Adicionar trecho”.</div>';persistEditorProjectDraft(false);}
$('#generateGuided')?.addEventListener('click',()=>{if(!manualSourceId)return;const start=+$('#guidedStart').value,end=+$('#guidedEnd').value;if(end<=start)return toast('Escolha um fim maior que o início');if(end>guidedTotal+0.01)return toast('O fim ultrapassa a duração do vídeo.');const clip={start,end,format:guidedFormat,crop_x:+$('#cropX').value/100,crop_zoom:Number($('#cropZoom')?.value||100)/100,settings:captureEditorSettings()};if(manualEditingIndex!==null){manualActiveClipIndex=manualEditingIndex;manualClipQueue[manualEditingIndex]=clip;manualEditingIndex=null;$('#generateGuided').textContent='＋ Adicionar trecho à lista';toast('Trecho atualizado ✓')}else{manualClipQueue.push(clip);manualActiveClipIndex=manualClipQueue.length-1;toast(`Trecho ${manualClipQueue.length} adicionado à lista ✓`)}renderManualClipQueue()});
$('#clipQueueList')?.addEventListener('click',e=>{
 const edit=e.target.closest('[data-edit-clip]'),remove=e.target.closest('[data-remove-clip]'),move=e.target.closest('[data-move-clip]');
 if(move){const i=+move.dataset.moveClip,j=i+(+move.dataset.direction);if(j>=0&&j<manualClipQueue.length){
  [manualClipQueue[i],manualClipQueue[j]]=[manualClipQueue[j],manualClipQueue[i]];
  const swapIndex=value=>value===i?j:value===j?i:value;
  manualActiveClipIndex=swapIndex(manualActiveClipIndex);manualEditingIndex=swapIndex(manualEditingIndex);renderManualClipQueue();
 }}
 if(edit){const i=+edit.dataset.editClip,c=manualClipQueue[i];if(!c)return;
  manualEditingIndex=i;manualActiveClipIndex=i;setFormat(c.format);applyEditorSettings(c.settings||{});
  $('#guidedStart').value=c.start;$('#guidedEnd').value=c.end;$('#cropX').value=Math.round(c.crop_x*100);$('#cropZoom').value=Math.round((c.crop_zoom||c.settings?.crop_zoom||1)*100);
  syncGuided();updateCrop();$('#generateGuided').textContent='Salvar alterações';renderManualClipQueue();toast('Trecho carregado para edição');
 }
 if(remove){const i=+remove.dataset.removeClip;manualClipQueue.splice(i,1);
  if(manualEditingIndex===i)manualEditingIndex=null;else if(manualEditingIndex!==null&&manualEditingIndex>i)manualEditingIndex--;
  if(manualActiveClipIndex===i)manualActiveClipIndex=null;else if(manualActiveClipIndex!==null&&manualActiveClipIndex>i)manualActiveClipIndex--;
  renderManualClipQueue();
 }
});
$('#clearClipQueue')?.addEventListener('click',()=>{manualClipQueue=[];manualEditingIndex=null;manualActiveClipIndex=null;renderManualClipQueue();$('#generateGuided').textContent='＋ Adicionar trecho à lista'});
$('#exportClipQueue')?.addEventListener('click',async()=>{if(!manualSourceId||!manualClipQueue.length)return;const btn=$('#exportClipQueue');btn.disabled=true;let done=0;try{for(const c of [...manualClipQueue]){btn.textContent=`Exportando ${done+1} de ${manualClipQueue.length}…`;const settings=c.settings||captureEditorSettings();await queuedApi('/api/jobs/guided',{method:'POST',body:JSON.stringify({video_id:manualSourceId,start_seconds:c.start,end_seconds:c.end,crop_x:c.crop_x,format:c.format,approval_mode:'manual',layout_mode:'auto',...settings})});done++;manualClipQueue.shift();persistEditorProjectDraft(false)}manualClipQueue=[];manualEditingIndex=null;manualActiveClipIndex=null;renderManualClipQueue();toast(`${done} cortes exportados com sucesso ✂`);showView('approvals');await loadJobs()}catch(e){console.error(e);toast(`Foram exportados ${done} cortes. Falha no próximo: ${e.message||'erro desconhecido'}`);await loadJobs();showView('approvals')}finally{btn.disabled=false;renderManualClipQueue()}});
$('#generateGuided')?.addEventListener('click',async()=>{if(manualSourceId)return;const start=+$('#guidedStart').value,end=+$('#guidedEnd').value;if(end<=start)return toast('Escolha um fim maior que o início');const btn=$('#generateGuided');btn.disabled=true;btn.textContent='Gerando corte…';try{const sug=guidedActiveSuggestion&&Math.abs(guidedActiveSuggestion.start-start)<1.5&&Math.abs(guidedActiveSuggestion.end-end)<1.5?guidedActiveSuggestion:null;await queuedApi('/api/jobs/guided',{method:'POST',body:JSON.stringify({video_id:$('#sourceVideo').value,start_seconds:start,end_seconds:end,crop_x:sug?.crop_x??(+$('#cropX').value/100),format:guidedFormat,approval_mode:$('#approval').value,creator_box:sug?.creator_box||null,focus_sequence:sug?.focus_sequence||[],layout_mode:'auto'})});toast(guidedFormat==='short'?'Short criado ✂':'Corte 16:9 criado ✂');showView('approvals');await loadJobs()}catch(e){console.error(e);if(e.code==='SOURCE_UPLOAD_REQUIRED')showSourceUpload(e.message);toast(e.message||'Não consegui gerar o corte guiado')}finally{btn.disabled=false;btn.textContent=guidedFormat==='short'?'✂ Gerar este Short':'✂ Gerar corte 16:9'}});
setFormat('short');
setStudioSource('file');
setCutMode('guided');
renderManualClipQueue();
function setEditorTab(tab){const current=['edit','style','publication'].includes(tab)?tab:'edit';[['edit','#editorPanelEdit'],['style','#editorPanelStyle'],['publication','#editorPanelPublication']].forEach(([key,sel])=>{const panel=$(sel);if(panel)panel.hidden=key!==current});$$('[data-editor-tab]').forEach(btn=>{const active=btn.dataset.editorTab===current;btn.classList.toggle('active',active);if(btn.getAttribute('role')==='tab')btn.setAttribute('aria-selected',String(active))});}
$$('[data-editor-tab]').forEach(btn=>btn.addEventListener('click',()=>{setEditorTab(btn.dataset.editorTab);const focus=btn.dataset.focusEditor;if(focus==='captions')$('#editorCaptionsGroup')?.scrollIntoView({behavior:'smooth',block:'center'});if(focus==='audio')$('#editorAudioGroup')?.scrollIntoView({behavior:'smooth',block:'center'})}));
function editorFormatLabel(format){return ({short:'9:16',horizontal:'16:9',square:'1:1',portrait:'4:5'})[format]||'9:16'}
function updateEditorPreview(){
 const video=$('#guidedVideo');if(!video)return;
 const title=String($('#editorOverlayText')?.value||'').trim();
 const titleOverlay=$('#editorTextOverlay'),captionOverlay=$('#editorCaptionOverlay');
 const titleEl=$('#editorTextOverlayTitle'),captionEl=$('#editorTextOverlayCaption');
 if(titleEl)titleEl.textContent=title;
 if(titleOverlay){titleOverlay.classList.toggle('is-empty',!title);titleOverlay.classList.remove('position-top','position-center','position-bottom');titleOverlay.classList.add('position-'+($('#editorOverlayPosition')?.value||'top'));titleOverlay.setAttribute('aria-hidden',String(!title))}
 const selectedStart=Math.max(0,Number($('#guidedStart')?.value||0));
 const clipTime=Math.max(0,Number(video.currentTime||0)-selectedStart);
 const timedCaption=editorGeneratedSubtitles.find(item=>clipTime>=Number(item.start)&&clipTime<Number(item.end));
 const manualCaption=String($('#editorSubtitleText')?.value||'').trim();
 const caption=editorGeneratedSubtitles.length?(timedCaption?.text||''):manualCaption;
 if(captionEl)captionEl.textContent=caption;
 if(captionOverlay){captionOverlay.classList.toggle('is-empty',!caption);captionOverlay.setAttribute('aria-hidden',String(!caption))}
 const brightness=1+(Number($('#editorBrightness')?.value||0)/100),contrast=Number($('#editorContrast')?.value||100)/100,saturation=Number($('#editorSaturation')?.value||100)/100;
 video.style.filter=`brightness(${Math.max(.5,brightness)}) contrast(${contrast}) saturate(${saturation})`;
 const volume=Number($('#editorVolume')?.value||100);
 video.volume=Math.max(0,Math.min(1,volume/100));video.muted=!!$('#editorMuteAudio')?.checked;
 if($('#editorBrightnessValue'))$('#editorBrightnessValue').textContent=String(Number($('#editorBrightness').value));
 if($('#editorContrastValue'))$('#editorContrastValue').textContent=`${contrast*100}%`;
 if($('#editorSaturationValue'))$('#editorSaturationValue').textContent=`${saturation*100}%`;
 if($('#editorVolumeValue'))$('#editorVolumeValue').textContent=`${volume}%`;
 if($('#editorCaptionCount'))$('#editorCaptionCount').textContent=editorGeneratedSubtitles.length?`${editorGeneratedSubtitles.length} segmentos gerados`:'Nenhuma legenda gerada';
 if($('#clearAutoCaptions'))$('#clearAutoCaptions').disabled=!editorGeneratedSubtitles.length;
 if($('#editorPreviewTime')&&guidedTotal)$('#editorPreviewTime').textContent=`Prévia em ${clock(guidedCurrentTime())} · ${editorFormatLabel(guidedFormat)}`;
}
function captureEditorSettings(){return {crop_zoom:Number($('#cropZoom')?.value||100)/100,overlay_text:String($('#editorOverlayText')?.value||'').trim(),overlay_position:$('#editorOverlayPosition')?.value||'top',subtitle_text:String($('#editorSubtitleText')?.value||'').trim(),auto_subtitles:editorGeneratedSubtitles,brightness:Number($('#editorBrightness')?.value||0)/100,contrast:Number($('#editorContrast')?.value||100)/100,saturation:Number($('#editorSaturation')?.value||100)/100,volume:Number($('#editorVolume')?.value||100)/100,mute_audio:!!$('#editorMuteAudio')?.checked,post_title:String($('#editorPostTitle')?.value||'').trim(),post_description:String($('#editorPostDescription')?.value||'').trim(),hashtags:String($('#editorHashtags')?.value||'').trim(),target_platforms:Array.from($$('.editorTargetPlatform:checked')).map(x=>x.value)}}
function applyEditorSettings(settings={}){editorGeneratedSubtitles=Array.isArray(settings.auto_subtitles)?settings.auto_subtitles:[];const set=(id,value)=>{const el=$(id);if(el&&value!==undefined&&value!==null)el.value=value};set('#cropZoom',Math.round(Number(settings.crop_zoom??1)*100));set('#editorOverlayText',settings.overlay_text||'');set('#editorOverlayPosition',settings.overlay_position||'top');set('#editorSubtitleText',settings.subtitle_text||'');set('#editorBrightness',Math.round(Number(settings.brightness||0)*100));set('#editorContrast',Math.round(Number(settings.contrast??1)*100));set('#editorSaturation',Math.round(Number(settings.saturation??1)*100));set('#editorVolume',Math.round(Number(settings.volume??1)*100));if($('#editorMuteAudio'))$('#editorMuteAudio').checked=!!settings.mute_audio;set('#editorPostTitle',settings.post_title||'');set('#editorPostDescription',settings.post_description||'');set('#editorHashtags',settings.hashtags||'');if(Array.isArray(settings.target_platforms))$$('.editorTargetPlatform').forEach(x=>x.checked=settings.target_platforms.includes(x.value));updateEditorPreview()}
async function generateEditorCaptions(){
 if(!manualSourceId){toast('Carregue um vídeo antes de gerar legendas.');return}
 const start=Number($('#guidedStart')?.value||0),end=Number($('#guidedEnd')?.value||0);
 if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start){toast('Selecione primeiro o início e o fim do corte.');return}
 const btn=$('#generateAutoCaptions'),status=$('#editorCaptionStatus');
 if(btn){btn.disabled=true;btn.textContent='⏳ Transcrevendo com OpenAI…'}
 if(status){status.textContent='Enviando somente o trecho selecionado para transcrição…';status.classList.remove('is-error','is-success');status.dataset.state='loading'}
 try{
  const result=await queuedApi('/api/editor/transcribe',{method:'POST',body:JSON.stringify({video_id:manualSourceId,start_seconds:start,end_seconds:end})},task=>{if(status)status.textContent=task.stage});
  editorGeneratedSubtitles=Array.isArray(result.segments)?result.segments:[];
  if(!editorGeneratedSubtitles.length)throw new Error('A OpenAI não retornou segmentos de legenda.');
  if($('#editorSubtitleText'))$('#editorSubtitleText').value='';
  updateEditorPreview();persistEditorProjectDraft(false);syncActiveClipSettings();
  if(status){status.textContent=`${editorGeneratedSubtitles.length} segmentos criados e sincronizados com a fala. Revise na prévia antes de exportar.`;status.dataset.state='success';status.classList.add('is-success')}
  toast('Legendas automáticas geradas ✓');
 }catch(error){
  console.error('Falha nas legendas automáticas',error);
  if(status){status.textContent=error.message||'Não consegui gerar as legendas.';status.dataset.state='error';status.classList.add('is-error')}
  toast(error.message||'Não consegui gerar as legendas');
 }finally{if(btn){btn.disabled=false;btn.textContent='✨ Gerar legendas automaticamente'}}
}
function syncActiveClipSettings(){const index=manualEditingIndex!==null?manualEditingIndex:manualActiveClipIndex;if(index===null||!manualClipQueue[index])return;manualClipQueue[index].settings=captureEditorSettings();persistEditorProjectDraft(false);renderManualClipQueue();}
function persistEditorProjectDraft(showToast=false){if(!manualSourceId)return;const data={version:1,source_id:manualSourceId,source_name:manualSourceName||$('#editorPreviewFileName')?.textContent||'Vídeo',name:String($('#editorProjectName')?.value||'Meu projeto').trim(),format:guidedFormat,settings:captureEditorSettings(),clips:manualClipQueue,active_clip_index:manualActiveClipIndex,saved_at:new Date().toISOString()};try{localStorage.setItem('cpm.editor.project.v1',JSON.stringify(data));if($('#editorSaveState'))$('#editorSaveState').textContent='Salvo neste navegador';if($('#restoreEditorProject'))$('#restoreEditorProject').hidden=false;if(showToast)toast('Rascunho salvo neste navegador ✓')}catch(e){console.warn('Falha ao salvar rascunho',e);if(showToast)toast('Não consegui salvar neste navegador')}}
function checkEditorDraft(){try{const d=JSON.parse(localStorage.getItem('cpm.editor.project.v1')||'null');if($('#restoreEditorProject'))$('#restoreEditorProject').hidden=!(d&&d.source_id)}catch{if($('#restoreEditorProject'))$('#restoreEditorProject').hidden=true}}
async function restoreEditorDraft(){let d;try{d=JSON.parse(localStorage.getItem('cpm.editor.project.v1')||'null')}catch{}if(!d?.source_id)return toast('Não há rascunho salvo neste navegador.');const b=$('#restoreEditorProject');if(b){b.disabled=true;b.textContent='Restaurando…'}try{const src=await api(`/api/editor/source/${encodeURIComponent(d.source_id)}`);manualSourceId=d.source_id;manualSourceName=d.source_name||'';manualClipQueue=Array.isArray(d.clips)?d.clips:[];manualEditingIndex=null;manualActiveClipIndex=Number.isInteger(d.active_clip_index)&&d.active_clip_index>=0&&d.active_clip_index<manualClipQueue.length?d.active_clip_index:(manualClipQueue.length?manualClipQueue.length-1:null);applyGuidedSource(src);setFormat(d.format||'short');applyEditorSettings(d.settings||{});if($('#editorProjectName'))$('#editorProjectName').value=d.name||'Meu projeto';$('#inlineGuided').hidden=false;document.querySelector('.studio-grid-revised')?.classList.add('guided-active','source-loaded');renderManualClipQueue();toast('Rascunho restaurado ✓')}catch(e){toast('O vídeo original não está mais no armazenamento do servidor. Envie-o novamente para continuar.')}finally{if(b){b.disabled=false;b.textContent='↻ Restaurar rascunho'}}}
$('#saveEditorProject')?.addEventListener('click',()=>persistEditorProjectDraft(true));
$('#restoreEditorProject')?.addEventListener('click',restoreEditorDraft);
$('#editorProjectName')?.addEventListener('input',()=>persistEditorProjectDraft(false));
$('#editorOverlayText')?.addEventListener('input',()=>{updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings()});
$('#editorOverlayPosition')?.addEventListener('change',()=>{updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings()});
$('#editorSubtitleText')?.addEventListener('input',()=>{if(editorGeneratedSubtitles.length)editorGeneratedSubtitles=[];updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings()});
$('#generateAutoCaptions')?.addEventListener('click',generateEditorCaptions);
$('#clearAutoCaptions')?.addEventListener('click',()=>{editorGeneratedSubtitles=[];updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings();if($('#editorCaptionStatus')){$('#editorCaptionStatus').textContent='Legendas automáticas removidas. Você pode gerar novamente ou digitar uma legenda manual.';$('#editorCaptionStatus').classList.remove('is-error','is-success')}toast('Legendas removidas')});
['#editorVolume','#editorBrightness','#editorContrast','#editorSaturation'].forEach(id=>$(id)?.addEventListener('input',()=>{updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings()}));
$('#editorMuteAudio')?.addEventListener('change',()=>{updateEditorPreview();persistEditorProjectDraft();syncActiveClipSettings()});
$('#cropX')?.addEventListener('input',()=>{updateCrop();persistEditorProjectDraft();syncActiveClipSettings()});$('#cropZoom')?.addEventListener('input',()=>{updateCrop();persistEditorProjectDraft();syncActiveClipSettings()});
$$('[data-format]').forEach(btn=>btn.addEventListener('click',()=>{if(manualEditingIndex===null)manualActiveClipIndex=null;setFormat(btn.dataset.format);persistEditorProjectDraft()}));
$$('.editorTargetPlatform').forEach(input=>input.addEventListener('change',()=>{persistEditorProjectDraft();syncActiveClipSettings()}));
function downloadEditorFrameCover(){downloadVideoFrame($('#guidedVideo'))}
window.downloadApprovalFrame=id=>downloadVideoFrame(document.querySelector(`[data-approval-job="${id}"] video`));
function downloadVideoFrame(video){if(!video||!video.videoWidth||!video.videoHeight)return toast('A prévia precisa estar carregada para baixar a capa.');const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;try{canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);canvas.toBlob(blob=>{if(!blob)return toast('Não consegui gerar a imagem da capa.');const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='corta-pra-mim-capa.jpg';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);toast('Frame baixado como capa ✓')},'image/jpeg',.92)}catch(e){console.error(e);toast('Esta fonte não permite capturar o frame. Use um arquivo enviado.')}}
$('#downloadFrameCover')?.addEventListener('click',downloadEditorFrameCover);
$('#guidedVideo')?.addEventListener('timeupdate',updateEditorPreview);
$('#guidedVideo')?.addEventListener('loadedmetadata',()=>{updateCrop();updateManualTimeline();updateEditorPreview()});
window.addEventListener('resize',()=>{if($('#inlineEditorBody')&&!$('#inlineEditorBody').hidden)updateCrop()});
setEditorTab('edit');applyEditorSettings();setFormat('short');checkEditorDraft();


function showUpgradeModal(p={}){let m=document.getElementById('upgradeModal');if(!m){m=document.createElement('div');m.id='upgradeModal';m.className='connect-modal open';m.innerHTML=`<div class="connect-box"><button class="modal-close" onclick="this.closest('.connect-modal').remove()">×</button><p class="eyebrow">TESTE CONCLUÍDO</p><h2>Você usou seus 3 vídeos grátis ✂</h2><p class="muted">Escolha um plano para continuar processando. Seus projetos continuam na sua conta.</p><div style="display:grid;gap:9px;margin:18px 0"><a class="ghost" href="/billing.html">Creator · preço em validação</a><a class="primary" href="/billing.html">Pro · preço em validação</a><a class="ghost" href="/billing.html">Unlimited · R$ 149,90/mês</a></div><small>O teste não reinicia ao criar outra conta para o mesmo canal.</small></div>`;document.body.appendChild(m)}}
const ptPlan=v=>({trial:'Teste gratuito',creator:'Creator',pro:'Pro',unlimited:'Ilimitado',master:'Master'})[v]||v||'—';
const ptStatus=v=>({trial:'Teste gratuito',active:'Ativo',payment_pending:'Pagamento pendente',payment_failed:'Pagamento recusado',past_due:'Pagamento em atraso',canceled:'Cancelado',expired:'Expirado'})[v]||v||'—';
const ptSource=v=>({self_signup:'Cadastro pelo site',paid:'Assinatura',admin_comp:'Cortesia',partner:'Parceria',master:'Administrador'})[v]||v||'—';
async function loadAdmin(){
  loadStorageAdmin();
  const rows=document.getElementById('adminRows'); if(!rows)return;
  try{
    const [sum,users]=await Promise.all([api('/api/admin/summary'),api('/api/admin/users')]);
    $('#adminUsersN').textContent=sum.users; $('#adminPayN').textContent=sum.payment_attention; $('#adminCompN').textContent=sum.complimentary;
    rows.innerHTML=users.map(u=>{const master=u.role==='master';const plan=u.display_plan||ptPlan(u.plan),status=u.display_status||ptStatus(u.status),source=u.display_source||ptSource(u.access_source);return `<tr><td><b>${u.name||''}</b><br><small>${u.email||''}</small></td><td><span class="admin-pill">${plan}</span></td><td>${status}</td><td>${source}</td><td>${u.ends_at?new Date(u.ends_at).toLocaleDateString('pt-BR'):'—'}</td><td>${master?'<span class="master-badge">🛡 Master</span>':`<select id="ap-${u.id}"><option value="trial">Teste gratuito</option><option value="creator">Creator</option><option value="pro">Pro</option><option value="unlimited">Ilimitado</option></select> <input id="ad-${u.id}" type="date"> <button class="ghost" onclick="grantAdminAccess('${u.id}')">Dar cortesia</button>`}</td></tr>`}).join('');
  }catch(e){rows.innerHTML=`<tr><td colspan="6">${e.message||'Não foi possível carregar o painel Master.'}</td></tr>`}
}
window.grantAdminAccess=async id=>{const plan=document.getElementById('ap-'+id)?.value,date=document.getElementById('ad-'+id)?.value;if(!date)return toast('Escolha a data final da cortesia.');try{await api('/api/admin/users/'+id+'/access',{method:'POST',body:JSON.stringify({plan,access_source:'admin_comp',ends_at:new Date(date+'T23:59:59Z').toISOString(),status:'active'})});toast('Cortesia atualizada ✓');loadAdmin()}catch(e){toast(e.message||'Não consegui atualizar a cortesia')}};
$('#adminRefresh')?.addEventListener('click',loadAdmin);
(async()=>{try{const me=await api('/api/me');const isMaster=me.role==='master';const ml=document.getElementById('masterLink');const mg=document.getElementById('masterNavGroup');if(ml)ml.hidden=!isMaster;if(mg)mg.hidden=!isMaster;if(isMaster){ml?.addEventListener('click',e=>{e.preventDefault();showView('admin');loadAdmin()});document.getElementById('masterNav')?.addEventListener('click',loadAdmin)}}catch{}})();


async function loadStorageAdmin(){
  const panel=document.getElementById('infraPanel');if(!panel)return;
  try{const d=await api('/api/admin/storage');if(!d.enabled){panel.hidden=true;return}panel.hidden=false;
  const gb=n=>(Number(n)/1e9).toFixed(3)+' GB';
  const label={normal:'Normal',alert:'Alerta',reduced:'Retenção reduzida',restricted:'Uploads restritos',blocked:'Uploads bloqueados'}[d.mode];
  document.getElementById('infraMetrics').innerHTML=`<p><b style="color:#68954f">${label} · ${d.percent}%</b> · novos arquivos: ${d.retention_days} dia(s)</p><progress value="${d.percent}" max="100" style="width:100%;accent-color:#68954f"></progress><p>Capacidade: ${gb(d.settings.capacity_bytes)} · usado: ${gb(d.used_bytes)} · reservado: ${gb(d.reserved_bytes)} · livre: ${gb(d.available_bytes)}</p><p>${d.files} arquivos · ${d.protected} protegidos · ${d.awaiting_delete} aguardando limpeza</p><p>Banco: ${d.db_bytes==null?'não medido':gb(d.db_bytes)} · ${escapeHtml(d.provider||"S3")} — estimativa de operações no mês: A ${d.operations.A||0}, B ${d.operations.B||0} (não é faturamento).</p>${d.download_cap_bytes?`<p>Estimativa de download hoje: ${gb(d.daily_operations?.download_bytes||0)} / ${gb(d.download_cap_bytes)} (limite preventivo)</p>`:""}`;
  const fields={capacity_bytes:'Capacidade em bytes',alert:'Alerta (%)',reduce:'Redução (%)',restrict:'Restrição (%)',block:'Bloqueio (%)',days_normal:'Retenção normal (dias)',days_alert:'Retenção alerta (dias)',days_reduce:'Retenção reduzida (dias)',days_restrict:'Retenção restrita (dias)',restricted_upload_bytes:'Limite por upload restrito (bytes)'};
  document.getElementById('infraSettings').innerHTML=`<h4>Configuração</h4><div class="admin-table-wrap">${Object.entries(fields).map(([k,v])=>`<label style="display:inline-block;margin:8px">${v}<input type="number" data-infra-key="${k}" value="${d.settings[k]}"></label>`).join('')}</div><button class="ghost" onclick="saveStorageSettings()">Salvar política</button> <button class="ghost" onclick="runStorageCleanup()">Executar limpeza segura</button>`;
  document.getElementById('infraDetails').innerHTML=`<h4>Consumo por usuário</h4>${d.users.map(u=>`<p>${escapeHtml(u.owner)} · ${u.files} arquivos · ${gb(u.bytes)}</p>`).join('')}<h4>Histórico de limpezas</h4>${d.history.map(h=>`<p>${new Date(h.created*1000).toLocaleString('pt-BR')} · ${escapeHtml(JSON.stringify(h.details))}</p>`).join('')||'<p>Sem limpezas registradas.</p>'}`;
  }catch(e){panel.hidden=false;document.getElementById('infraMetrics').textContent='Não foi possível carregar: '+e.message}
}
async function saveStorageSettings(){try{const body=Object.fromEntries([...document.querySelectorAll('[data-infra-key]')].map(e=>[e.dataset.infraKey,Number(e.value)]));await api('/api/admin/storage/settings',{method:'POST',body:JSON.stringify(body)});toast('Política atualizada');loadStorageAdmin()}catch(e){toast(e.message)}}
async function runStorageCleanup(){if(!confirm('Excluir apenas arquivos elegíveis, preservando pendências e agendamentos?'))return;try{await api('/api/admin/storage/cleanup',{method:'POST'});loadStorageAdmin();toast('Limpeza concluída')}catch(e){toast(e.message)}}
async function loadStorageFiles(){const p=document.getElementById('storageFilesPanel');if(!p)return;try{const d=await api('/api/storage/files');p.hidden=!d.enabled;if(!d.enabled)return;const el=document.getElementById('storageFiles');el.replaceChildren();for(const f of d.files){const row=document.createElement('p');row.textContent=f.path.split('/').pop()+' · '+(f.size_bytes/1e6).toFixed(1)+' MB · '+(f.protected?'Protegido por publicação':new Date(f.expires*1000).toLocaleString('pt-BR'));if(f.state==='ready'){const a=document.createElement('a');a.href=API+'/api/storage/download/'+f.path.split('/').map(encodeURIComponent).join('/');a.textContent=' Baixar ';row.append(a)}if(!f.protected){const b=document.createElement('button');b.className='ghost';b.textContent='Excluir';b.onclick=async()=>{if(!confirm('Excluir este arquivo? O histórico será mantido.'))return;try{await api('/api/storage/files/delete',{method:'POST',body:JSON.stringify({path:f.path})});loadStorageFiles();await loadJobs()}catch(e){toast(e.message)}};row.append(b)}el.append(row)}if(!d.files.length)el.textContent='Nenhum arquivo disponível.'}catch(e){console.warn('Inventário indisponível',e)}}
document.addEventListener('click',e=>{if(e.target.closest('[data-view="videos"]'))loadStorageFiles()});
loadStorageFiles();

async function refreshStoragePublication(id){try{await api('/api/publications/'+id+'/refresh-status',{method:'POST'});await loadPublications();toast('Status consultado')}catch(e){toast(e.message)}}
