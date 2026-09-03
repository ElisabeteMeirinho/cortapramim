const API=(['127.0.0.1','localhost'].includes(location.hostname)&&location.port==='5500')?'http://127.0.0.1:8000':location.origin;
let videos=[]; let currentFilter='all'; let currentUser=null; let youtubeConnected=false;
const $=s=>document.querySelector(s); const $$=s=>document.querySelectorAll(s);
const titles={dashboard:'Boa noite. O que vamos cortar hoje?',videos:'Seus vídeos. A IA escolhe os momentos.',studio:'Diz como quer. A IA corta.',approvals:'Só falta o seu OK.',schedule:'Publicar também pode ser automático.',settings:'Ensine seu estilo à IA.'};
function toast(msg){const t=$('#toast');t.textContent=msg;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2800)}
function showView(view){$$('.view').forEach(x=>x.classList.remove('active'));$(`#${view}`)?.classList.add('active');$$('.nav').forEach(x=>x.classList.toggle('active',x.dataset.view===view));$('#pageTitle').textContent=titles[view]||'Corta Pra Mim';window.scrollTo(0,0);if(view==='schedule')loadPublications()}
$$('[data-view]').forEach(el=>el.addEventListener('click',()=>showView(el.dataset.view)));
async function api(path,opts={}){const r=await fetch(API+path,{credentials:'include',headers:{'Content-Type':'application/json',...(opts.headers||{})},...opts});if(!r.ok){const raw=await r.text();let data=null;try{data=JSON.parse(raw)}catch{}const detail=data?.detail;const payload=(detail&&typeof detail==='object')?detail:null;const message=payload?.message||(typeof detail==='string'?detail:raw)||'Erro na API';const err=new Error(message);err.status=r.status;err.code=payload?.code||null;err.detail=payload||detail;throw err}return r.json()}
function connect(){location.href=API+'/auth/youtube'}
['#connectTop','#connectSide','#connectCard'].forEach(id=>$(id)?.addEventListener('click',connect));

function renderUser(user){
  currentUser=user;
  $('#userName').textContent=user.name||user.email||'Conta Google'; if($('#userNameMenu')) $('#userNameMenu').textContent=user.name||user.email||'Conta Google';
  $('#userEmail').textContent=user.email||'';
  const avatar=$('#userAvatar');
  if(user.picture){avatar.style.backgroundImage=`url('${user.picture}')`;avatar.textContent='';avatar.classList.add('has-photo')}
  else{avatar.textContent=(user.name||user.email||'U').slice(0,1).toUpperCase()}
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
    $('#apiStatus').textContent=s.connected?'YOUTUBE ON':'API ON';
    if(s.connected){
      $('#connectTop').textContent='✓ YouTube conectado';
      $('#connectSide').textContent='✓ YouTube conectado';
      await loadChannel(); await loadVideos();
    }else{
      $('#videoGrid').innerHTML='<div class="empty panel">Conecte o YouTube para sincronizar automaticamente seus vídeos e lives.</div>';
    }
    await loadJobs();
  }catch(e){console.error(e)}
  const qs=new URLSearchParams(location.search);
  if(qs.get('connected')){history.replaceState({},'',location.pathname);toast('YouTube conectado ✂')}
  if(qs.get('login')){history.replaceState({},'',location.pathname);toast('Login realizado com sua Conta Google ✓')}
}

async function loadChannel(){try{const c=await api('/api/channel');$('#channelName').textContent=c.title;$('#channelState').innerHTML=`<div class="yt-circle">▶</div><p><b>${c.subscriberCount}</b> inscritos · ${c.videoCount} vídeos<br>${c.viewCount} visualizações</p><button class="ghost" onclick="showView('videos')">Abrir biblioteca</button>`}catch(e){console.error(e)}}
async function loadVideos(){try{videos=await api('/api/videos');renderVideos();const sel=$('#sourceVideo');sel.innerHTML='<option value="">Selecione um vídeo sincronizado</option>'+videos.map(v=>`<option value="${v.id}">${escapeHtml(v.title)}</option>`).join('')}catch(e){$('#videoGrid').innerHTML='<div class="empty panel">Não consegui carregar os vídeos. Confira a conexão com o YouTube.</div>'}}
function renderVideos(){const list=currentFilter==='all'?videos:videos.filter(v=>v.kind===currentFilter);$('#videoGrid').innerHTML=list.length?list.map(v=>`<article class="video-card"><div class="thumb" style="background-image:url('${v.thumbnail||''}')"><span class="kind">${v.kind==='live'?'● LIVE':'▶ VÍDEO'}</span><span class="duration">${v.duration||'—'}</span></div><div class="video-info"><h3>${escapeHtml(v.title)}</h3><div class="video-meta"><span>${formatDate(v.publishedAt)}</span><span>${v.views||''}</span></div><button class="primary" onclick="useVideo('${v.id}')">✦ Criar cortes</button></div></article>`).join(''):'<div class="empty panel">Nada por aqui.</div>'}
$$('.tab').forEach(t=>t.addEventListener('click',()=>{$$('.tab').forEach(x=>x.classList.remove('active'));t.classList.add('active');currentFilter=t.dataset.filter;renderVideos()}));
$('#refreshVideos')?.addEventListener('click',loadVideos);window.useVideo=id=>{$('#sourceVideo').value=id;showView('studio')};
$('#quantity')?.addEventListener('input',e=>$('#qtyValue').textContent=`${e.target.value} cortes`);
function setCreateState(kind,message){
  const box=$('#createStatus');
  if(!box)return;
  if(!message){box.hidden=true;box.textContent='';box.className='create-status';return}
  box.hidden=false;box.textContent=message;box.className=`create-status${kind?` ${kind}`:''}`;
}
$('#jobForm')?.addEventListener('submit',async e=>{
  e.preventDefault();
  if(cutMode==='guided'){
    $('#openGuidedEditor')?.click();
    return;
  }
  if(!youtubeConnected){toast('Conecte o YouTube para usar a captura automática');return}
  const payload={video_id:$('#sourceVideo').value,min_seconds:+$('#minSec').value,max_seconds:+$('#maxSec').value,quantity:+$('#quantity').value,focus:$('#focus').value,keywords:$('#keywords').value.split(',').map(x=>x.trim()).filter(Boolean),approval_mode:$('#approval').value,create_thumbnail:$('#thumbnail').checked,source_mode:'youtube_auto'};
  if(!payload.video_id){toast('Escolha um vídeo do YouTube primeiro');return}
  if(payload.min_seconds>payload.max_seconds){toast('A duração mínima não pode ser maior que a máxima');return}
  const btn=$('#createCutsBtn');
  if(btn){btn.disabled=true;btn.textContent='⏳ Preparando vídeo e criando cortes…'}
  setCreateState('', 'O Corta Pra Mim está preparando o vídeo do YouTube e gerando os cortes. Na primeira vez isso pode levar alguns minutos.');
  try{
    const result=await api('/api/jobs',{method:'POST',body:JSON.stringify(payload)});
    const n=result?.created?.length||payload.quantity;
    setCreateState('ok', `${n} corte${n===1?'':'s'} criado${n===1?'':'s'} com sucesso.`);
    toast('Cortes criados ✂');
    showView('approvals');
    await loadJobs();
  }catch(err){
    console.error('Erro ao criar cortes',err);
    const msg=err.status===401?'Conecte sua conta e o YouTube':`Não consegui criar os cortes. ${String(err.message||'').slice(0,180)}`;
    setCreateState('error', msg);
    toast('Erro ao criar os cortes');
  }finally{
    if(btn){btn.disabled=false;btn.textContent='✦ Analisar e criar cortes'}
  }
});
function approvalDefaultTitle(job){return job.source_mode==='guided'?'Meu Short #Shorts':'Novo Short #Shorts'}
function approvalDefaultDescription(){return 'Corte criado com Corta Pra Mim.\n\n#Shorts'}
function approvalCard(job){
  const isShort=job.type==='Short';
  return `<article class="approval-card panel" data-approval-job="${job.id}">
    <div class="approval-preview">${job.preview_url?`<video controls preload="metadata" src="${API}${job.preview_url}"></video>`:''}<span>${isShort?'9:16':'16:9'}</span></div>
    <div class="approval-main">
      <div class="approval-head"><div><small>${escapeHtml(job.source_mode==='guided'?'CORTE GUIADO':'CORTE AUTOMÁTICO')}</small><h3>${escapeHtml(job.title)}</h3><span>${fmtTime(job.start_seconds)} → ${fmtTime(job.end_seconds)} · ${escapeHtml(job.duration||'')}</span></div><b>${isShort?'SHORT':'VÍDEO'}</b></div>
      <div class="approval-publish-fields">
        <label>Título no YouTube<input class="approval-title" maxlength="100" value="${escapeHtml(approvalDefaultTitle(job))}"></label>
        <label>Descrição<textarea class="approval-description" maxlength="5000" rows="3">${escapeHtml(approvalDefaultDescription())}</textarea></label>
        <div class="approval-meta-row"><label>Privacidade<select class="approval-privacy"><option value="public">Público</option><option value="unlisted">Não listado</option><option value="private">Privado</option></select></label><label class="kids-check"><input class="approval-kids" type="checkbox"> Conteúdo para crianças</label></div>
      </div>
      <div class="approval-schedule" hidden>
        <div class="approval-schedule-fields">
          <label>Data da publicação
            <input class="approval-date" type="hidden">
            <button class="calendar-trigger" type="button" onclick="toggleApprovalCalendar(${job.id})">📅 <span class="calendar-trigger-text">Escolher data</span></button>
            <div class="approval-calendar" hidden>
              <div class="calendar-head"><button type="button" onclick="shiftApprovalMonth(${job.id},-1)">‹</button><b class="calendar-month"></b><button type="button" onclick="shiftApprovalMonth(${job.id},1)">›</button></div>
              <div class="calendar-week"><span>D</span><span>S</span><span>T</span><span>Q</span><span>Q</span><span>S</span><span>S</span></div>
              <div class="calendar-days"></div>
            </div>
          </label>
          <label>Horário<input class="approval-time" type="time" step="60"></label>
        </div>
        <button class="primary" type="button" onclick="confirmApproveSchedule(${job.id})">✓ Confirmar agendamento</button>
      </div>
      <div class="approval-actions">
        <button class="ghost" type="button" onclick="approveOnly(${job.id})">✓ Aprovar somente</button>
        <button class="ghost" type="button" onclick="toggleApprovalSchedule(${job.id})">◷ Aprovar e agendar</button>
        <button class="primary" type="button" onclick="approveAndPublish(${job.id})">▶ Aprovar e publicar</button>
        <button class="danger" type="button" onclick="reject(${job.id})">× Reprovar</button>
      </div>
      <div class="approval-status" hidden></div>
    </div>
  </article>`;
}
async function loadJobs(){
  try{
    const jobs=await api('/api/jobs');
    const pendingJobs=jobs.filter(j=>String(j.status)==='Pronto para aprovação');
    $('#approvalBadge').textContent=pendingJobs.length;$('#waitingMetric').textContent=pendingJobs.length;
    $('#jobList').innerHTML=pendingJobs.length?pendingJobs.map(approvalCard).join(''):'<div class="empty panel">Nenhum corte aguardando aprovação.</div>';
    $$('.approval-card').forEach(card=>{const id=card.dataset.approvalJob;initApprovalCalendar(id)});
  }catch(e){console.error(e);$('#jobList').innerHTML='<div class="empty panel">Não consegui carregar a fila. Confira o backend.</div>'}
}
function fmtTime(sec){sec=Math.max(0,Math.floor(Number(sec)||0));const m=Math.floor(sec/60),s=sec%60;return `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`}
function approvalPayload(id,scheduled=false){
  const card=document.querySelector(`[data-approval-job="${id}"]`);if(!card)return null;
  const title=card.querySelector('.approval-title').value.trim();if(!title){toast('Digite um título para o YouTube');return null}
  let publishAt=null;
  if(scheduled){const date=card.querySelector('.approval-date').value,time=card.querySelector('.approval-time').value;if(!date||!time){toast('Escolha a data e a hora');return null}const d=new Date(`${date}T${time}:00`);if(Number.isNaN(d.getTime())||d<=new Date()){toast('Escolha uma data e hora futuras');return null}publishAt=d.toISOString()}
  return {title,description:card.querySelector('.approval-description').value,privacy_status:card.querySelector('.approval-privacy').value,publish_at:publishAt,made_for_kids:card.querySelector('.approval-kids').checked};
}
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
  return `<article class="publication-history-card panel"><div class="history-thumb">${job.preview_url?`<video controls preload="metadata" src="${API}${job.preview_url}"></video>`:''}</div><div class="history-copy"><div class="history-badges"><small>${scheduled?'AGENDADO':'PUBLICADO'}</small><small class="format-history">${kind}</small></div><h3>${escapeHtml(p.title||job.title)}</h3><span>${scheduled?'Publicação agendada para':'Publicado em'} ${escapeHtml(when)}</span></div><div class="history-status"><b>${escapeHtml(job.status)}</b>${p.youtube_url?`<a href="${p.youtube_url}" target="_blank" rel="noreferrer">Abrir no YouTube ↗</a>`:''}</div></article>`;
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

$('#saveSettings')?.addEventListener('click',e=>{e.preventDefault();localStorage.setItem('cpm-tone',$('#tone').value);localStorage.setItem('cpm-auto-monitor',$('#autoMonitor')?.checked?'1':'0');toast('Preferências salvas')});
$('#userButton')?.addEventListener('click',()=>$('#userMenu').classList.toggle('open'));
document.addEventListener('click',e=>{if(!e.target.closest('.user-account')){$('#userMenu')?.classList.remove('open');$('#userButton')?.setAttribute('aria-expanded','false')}});
$('#logoutBtn')?.addEventListener('click',async()=>{try{await api('/auth/logout',{method:'POST'});}finally{location.href='home.html?logout=1'}});
function escapeHtml(s=''){return String(s).replace(/[&<>'"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]))}function formatDate(d){if(!d)return'';return new Date(d).toLocaleDateString('pt-BR',{day:'2-digit',month:'short',year:'numeric'})}
init();

// v7 — Editor guiado integrado ao painel da direita
let cutMode='auto', guidedTotal=0, guidedSource=null, guidedFormat='short', selectionPreviewing=false;
function parseClock(v){const p=String(v).trim().split(':').map(Number);if(p.some(Number.isNaN))return null;if(p.length===2)return p[0]*60+p[1];if(p.length===3)return p[0]*3600+p[1]*60+p[2];return Number(v)}
function clock(sec){sec=Math.max(0,Math.floor(Number(sec)||0));const h=Math.floor(sec/3600),m=Math.floor((sec%3600)/60),ss=sec%60;return h?`${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(ss).padStart(2,'0')}`:`${String(m).padStart(2,'0')}:${String(ss).padStart(2,'0')}`}
function syncGuided(fromText=false){if(!guidedTotal)return;let a=fromText?parseClock($('#guidedStartText').value):+$('#guidedStart').value;let b=fromText?parseClock($('#guidedEndText').value):+$('#guidedEnd').value;if(a==null||b==null)return;a=Math.max(0,Math.min(a,guidedTotal-1));b=Math.max(a+1,Math.min(b,guidedTotal));$('#guidedStart').value=a;$('#guidedEnd').value=b;$('#guidedStartText').value=clock(a);$('#guidedEndText').value=clock(b);$('#guidedDuration').textContent=`${Math.round(b-a)}s`;}
function cropLabel(v){return v<33?'Esquerda':v>67?'Direita':'Centro'}
function updateCrop(){const w=$('#cropWindow');if(!w)return;const v=Math.max(0,Math.min(100,+$('#cropX').value||0));if(guidedFormat==='horizontal'){w.classList.add('horizontal');w.style.left='0';w.setAttribute('aria-valuenow','50');w.querySelector('span').textContent='16:9';$('#cropPositionLabel').textContent='Quadro completo';return}w.classList.remove('horizontal');w.style.left=`${(v/100)*66.25}%`;w.setAttribute('aria-valuenow',String(Math.round(v)));w.querySelector('span').textContent='9:16';$('#cropPositionLabel').textContent=cropLabel(v);}
function setInlineLoading(message,{busy=false,error=false}={}){const box=$('#inlineLoading');if(!box)return;box.hidden=false;box.classList.toggle('busy',busy);box.classList.toggle('error',error);const copy=box.querySelector('.loading-copy');if(copy)copy.textContent=message;else box.textContent=message;}
function setCropFromClientX(clientX){if(guidedFormat!=='short')return;const stage=$('#editorStage'),w=$('#cropWindow');if(!stage||!w)return;const sr=stage.getBoundingClientRect(),wr=w.getBoundingClientRect();const maxLeft=Math.max(1,sr.width-wr.width);const desired=clientX-sr.left-wr.width/2;const left=Math.max(0,Math.min(maxLeft,desired));const pct=(left/maxLeft)*100;$('#cropX').value=pct;updateCrop();}
let cropDragging=false;
function beginCropDrag(e){if(guidedFormat!=='short')return;cropDragging=true;const w=$('#cropWindow');w.classList.add('dragging');try{w.setPointerCapture(e.pointerId)}catch{}setCropFromClientX(e.clientX);e.preventDefault();}
function moveCropDrag(e){if(!cropDragging)return;setCropFromClientX(e.clientX);e.preventDefault();}
function endCropDrag(e){if(!cropDragging)return;cropDragging=false;const w=$('#cropWindow');w?.classList.remove('dragging');try{w?.releasePointerCapture(e.pointerId)}catch{}}

function setFormat(format){guidedFormat=format;$$('[data-format]').forEach(b=>b.classList.toggle('active',b.dataset.format===format));$('#formatBadge').textContent=format==='short'?'9:16':'16:9';$('#formatHelp').textContent=format==='short'?'O vídeo completo fica ao fundo. Arraste a moldura para escolher o que aparecerá no celular.':'Para PC, o corte mantém o quadro horizontal completo. Você só escolhe o início e o fim.';$('#cropControls').hidden=format==='horizontal';$('#generateGuided').textContent=format==='short'?'✂ Gerar este Short':'✂ Gerar corte 16:9';updateCrop();}
async function resetSourceToYoutube(){const id=$('#sourceVideo').value;if(!id)return;try{await api(`/api/editor/source/${encodeURIComponent(id)}/use-youtube`,{method:'POST'});hideSourceUpload();const badge=$('#sourceOriginBadge');if(badge){badge.hidden=true;badge.textContent=''}const autoStatus=$('#autoUploadStatus');if(autoStatus){autoStatus.hidden=true;autoStatus.textContent=''}setCreateState('', '');toast('Fonte redefinida para YouTube');if(cutMode==='guided')prepareInlineEditor();}catch(e){console.error(e);toast('Não consegui redefinir a fonte')}}
function hideSourceUpload(){const box=$('#sourceUploadFallback');if(box)box.hidden=true;const input=$('#sourceUploadFile');if(input)input.value='';}
function showSourceUpload(message){const box=$('#sourceUploadFallback');if(!box)return;box.hidden=false;const copy=$('#sourceUploadMessage');if(copy)copy.textContent=message||'O YouTube bloqueou a captura automática no servidor. Envie o arquivo original deste vídeo para continuar.';}
async function uploadSourceFileForVideo(file,videoId){
  if(!file||!videoId)throw new Error('Escolha um vídeo do YouTube e um arquivo para enviar.');
  const form=new FormData();form.append('file',file);
  const r=await fetch(API+`/api/editor/source/${encodeURIComponent(videoId)}/upload`,{method:'POST',credentials:'include',body:form});
  const raw=await r.text();let data=null;try{data=JSON.parse(raw)}catch{}
  if(!r.ok){const detail=data?.detail;throw new Error((detail&&typeof detail==='object'?detail.message:detail)||raw||'Falha no envio do vídeo')}
  return data;
}
function applyGuidedSource(src){guidedSource=src;guidedTotal=src.duration_seconds;const end=Math.min(45,guidedTotal);$('#guidedStart').max=guidedTotal;$('#guidedEnd').max=guidedTotal;$('#guidedStart').value=0;$('#guidedEnd').value=end;$('#guidedVideo').src=API+src.source_url;$('#cropX').value=50;syncGuided();updateCrop();hideSourceUpload();const loading=$('#inlineLoading');if(loading){loading.hidden=true;loading.classList.remove('busy','error')}const badge=$('#sourceOriginBadge');if(badge){badge.hidden=false;badge.textContent=src.source_mode==='upload'?'Fonte: arquivo enviado':'Fonte: YouTube'}$('#inlineEditorBody').hidden=false;}
async function prepareInlineEditor(){if(cutMode!=='guided')return;const id=$('#sourceVideo').value;hideSourceUpload();if(!id){setInlineLoading('Escolha um vídeo de origem para começar.');$('#inlineEditorBody').hidden=true;return}setInlineLoading('Preparando vídeo…',{busy:true});$('#inlineEditorBody').hidden=true;try{const src=await api(`/api/editor/source/${encodeURIComponent(id)}`);applyGuidedSource(src);}catch(e){console.error(e);if(e.code==='SOURCE_UPLOAD_REQUIRED'||e.status===409){setInlineLoading('A captura automática foi bloqueada pelo YouTube neste servidor.',{error:true});showSourceUpload(e.message);return}setInlineLoading(`Não consegui preparar o vídeo: ${String(e.message||'erro desconhecido').slice(0,180)}`,{error:true});}}
$$('[data-cut-mode]').forEach(btn=>btn.addEventListener('click',()=>{cutMode=btn.dataset.cutMode;$$('[data-cut-mode]').forEach(x=>x.classList.toggle('active',x===btn));$('#autoOptions').hidden=cutMode==='guided';$('#openGuidedEditor').hidden=true;$('#autoPreset').hidden=cutMode==='guided';$('#inlineGuided').hidden=cutMode!=='guided';$('#modeHint').textContent=cutMode==='guided'?'Escolha o trecho e, para Short, posicione a moldura 9:16 sobre o vídeo completo.':'A IA cria os cortes automaticamente usando suas preferências.';if(cutMode==='guided')prepareInlineEditor();}));
$('#sourceVideo')?.addEventListener('change',async()=>{const id=$('#sourceVideo').value;if(id){try{await api(`/api/editor/source/${encodeURIComponent(id)}/use-youtube`,{method:'POST'})}catch(e){console.error(e)}}hideSourceUpload();const badge=$('#sourceOriginBadge');if(badge){badge.hidden=true;badge.textContent=''}const autoStatus=$('#autoUploadStatus');if(autoStatus){autoStatus.hidden=true;autoStatus.textContent=''}setCreateState('', '');if(cutMode==='guided')prepareInlineEditor()});
$('#sourceUploadBtn')?.addEventListener('click',()=>$('#sourceUploadFile')?.click());
$('#sourceUploadFile')?.addEventListener('change',async e=>{const file=e.target.files?.[0];const id=$('#sourceVideo').value;if(!file||!id)return;const btn=$('#sourceUploadBtn');btn.disabled=true;btn.textContent='⏳ Enviando vídeo…';setInlineLoading('Enviando o vídeo para preparar o editor…',{busy:true});try{const data=await uploadSourceFileForVideo(file,id);toast('Vídeo enviado. Editor pronto ✂');applyGuidedSource(data);}catch(err){console.error(err);setInlineLoading(`Não consegui enviar o vídeo: ${String(err.message||'erro').slice(0,180)}`,{error:true});showSourceUpload('Tente novamente com MP4, MOV, M4V, WEBM ou MKV.');}finally{btn.disabled=false;btn.textContent='↑ Enviar vídeo para continuar';}});

$$('[data-format]').forEach(btn=>btn.addEventListener('click',()=>setFormat(btn.dataset.format)));
$('#guidedStart')?.addEventListener('input',()=>syncGuided());$('#guidedEnd')?.addEventListener('input',()=>syncGuided());$('#guidedStartText')?.addEventListener('change',()=>syncGuided(true));$('#guidedEndText')?.addEventListener('change',()=>syncGuided(true));
$('#guidedStart')?.addEventListener('change',()=>{$('#guidedVideo').currentTime=+$('#guidedStart').value});
$('#cropWindow')?.addEventListener('pointerdown',beginCropDrag);$('#cropWindow')?.addEventListener('pointermove',moveCropDrag);$('#cropWindow')?.addEventListener('pointerup',endCropDrag);$('#cropWindow')?.addEventListener('pointercancel',endCropDrag);
$('#cropWindow')?.addEventListener('keydown',e=>{if(guidedFormat!=='short'||!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();const delta=e.key==='ArrowLeft'?-2:2;$('#cropX').value=Math.max(0,Math.min(100,(+$('#cropX').value||50)+delta));updateCrop();});
$('#previewSelection')?.addEventListener('click',()=>{const v=$('#guidedVideo');v.currentTime=+$('#guidedStart').value;selectionPreviewing=true;v.play();});
$('#guidedVideo')?.addEventListener('timeupdate',()=>{if(selectionPreviewing && $('#guidedVideo').currentTime>=+$('#guidedEnd').value){$('#guidedVideo').pause();selectionPreviewing=false;}});
$('#generateGuided')?.addEventListener('click',async()=>{const start=+$('#guidedStart').value,end=+$('#guidedEnd').value;if(end<=start)return toast('Escolha um fim maior que o início');const btn=$('#generateGuided');btn.disabled=true;btn.textContent='Gerando corte…';try{await api('/api/jobs/guided',{method:'POST',body:JSON.stringify({video_id:$('#sourceVideo').value,start_seconds:start,end_seconds:end,crop_x:+$('#cropX').value/100,format:guidedFormat,approval_mode:$('#approval').value})});toast(guidedFormat==='short'?'Short criado ✂':'Corte 16:9 criado ✂');showView('approvals');await loadJobs()}catch(e){console.error(e);toast('Não consegui gerar o corte guiado')}finally{btn.disabled=false;btn.textContent=guidedFormat==='short'?'✂ Gerar este Short':'✂ Gerar corte 16:9'}});
setFormat('short');
