'use strict';
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const stateNames = {QUEUED:'排队中',RUNNING:'检查中',SUCCEEDED:'已完成',FAILED:'执行失败',CANCELLED:'已取消'};
const ruleNames = {readme:'README',requirements:'requirements.txt',source:'Python 源码',docs:'docs 文档',tests:'自动测试'};
// getRandomValues is also available on LAN HTTP pages (randomUUID may not be).
function requestUUID(){const b=crypto.getRandomValues(new Uint8Array(16));b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;const h=[...b].map(v=>v.toString(16).padStart(2,'0'));return h.slice(0,4).join('')+'-'+h.slice(4,6).join('')+'-'+h.slice(6,8).join('')+'-'+h.slice(8,10).join('')+'-'+h.slice(10).join('')}
let token=localStorage.getItem('checode-token')||'', adminToken='', selected=[], records=[], currentTask='', uploading=false, refreshBusy=false, toastTimer;
const dt = t => new Date(t*1000).toLocaleString('zh-CN',{hour12:false});
const typesText = t => t.map(v=>v==='code'?'静态检查':'提交包体检').join(' + ');
function notice(text){$('#toast').textContent=text;$('#toast').classList.remove('hidden');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.add('hidden'),5500)}
async function api(path,options={},credential=token){
  const response=await fetch(path,{...options,headers:{...(credential?{Authorization:'Bearer '+credential}:{}),...(options.headers||{})},signal:options.signal||AbortSignal.timeout(15000)});
  if(!response.ok){let data;try{data=await response.json()}catch{data={detail:'请求失败'}}const error=new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));error.status=response.status;throw error}
  return response.status===204?null:response.json();
}
function badge(state){return `<span class="pill ${state==='SUCCEEDED'?'done':state==='FAILED'?'failed':state==='CANCELLED'?'cancelled':state==='QUEUED'?'wait':''}">${stateNames[state]||esc(state)}</span>`}
function chosen(){return{types:[...document.querySelectorAll('[name=type]:checked')].map(x=>x.value).sort(),rules:$('#package').checked?[...document.querySelectorAll('[name=rule]:checked')].map(x=>x.value).sort():[]}}
function fileSize(n){return n<1024*1024?(n/1024).toFixed(1)+' KB':(n/1024/1024).toFixed(2)+' MB'}
function fileIdentity(f){return JSON.stringify([f.name,f.size,f.lastModified])}
function renderFiles(){
  $('#drop').classList.toggle('has-files',selected.length>0);
  $('#choose-files').textContent=selected.length?'＋ 继续添加文件':'选择项目文件';
  $('#filelist').innerHTML=selected.length?`<div class="files-heading"><span>已选择 ${selected.length} / 5 个文件</span><span>合计 ${fileSize(selected.reduce((sum,f)=>sum+f.size,0))}</span></div><ul class="selected-files">${selected.map((f,i)=>`<li><span class="file-kind" aria-hidden="true">ZIP</span><div class="selected-file-info"><strong>${esc(f.name)}</strong><small>${fileSize(f.size)} · 已选择</small></div><button type="button" class="remove-file" data-remove="${i}" aria-label="移除 ${esc(f.name)}">移除</button></li>`).join('')}</ul>`:'<p class="files-empty">尚未选择文件，可拖入或点击上方按钮添加</p>';
  $('#filelist').querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{if(uploading)return notice('正在提交，请等待上传完成后再调整文件。');selected.splice(Number(b.dataset.remove),1);renderFiles()});
}
function setFiles(files){if(uploading)return notice('正在提交，请等待上传完成后再添加文件。');const array=[...files];if(array.some(f=>!f.name.toLowerCase().endsWith('.zip')||f.size>2*1024*1024*1024||!f.size)){notice('请选择非空 ZIP，每个不超过 2 GB。');return}const combined=[...selected];for(const f of array){if(!combined.some(old=>fileIdentity(old)===fileIdentity(f)))combined.push(f)}if(combined.length>5)return notice('每批最多 5 个文件，请先移除不需要的文件再添加。');selected=combined;renderFiles()}
$('#files').addEventListener('change',e=>{setFiles(e.target.files);e.target.value=''});
$('#choose-files').onclick=e=>{e.preventDefault();$('#files').click()};
$('#drop').ondragover=e=>{e.preventDefault();$('#drop').classList.add('dragging')};
$('#drop').ondragleave=()=>$('#drop').classList.remove('dragging');
$('#drop').ondrop=e=>{e.preventDefault();$('#drop').classList.remove('dragging');setFiles(e.dataTransfer.files)};
$('#package').onchange=()=>$('#rules').classList.toggle('hidden',!$('#package').checked);
function pending(){try{return JSON.parse(localStorage.getItem('checode-pending')||'{}')}catch{return{}}}
function savePending(value){localStorage.setItem('checode-pending',JSON.stringify(value))}
function requestKey(file,options){return JSON.stringify([file.name,file.size,file.lastModified,options,token.slice(0,10)])}
function upload(file,options,id,onprogress){return new Promise((resolve,reject)=>{const xhr=new XMLHttpRequest();const query=new URLSearchParams({request_id:id,name:file.name,types:options.types.join(','),rules:options.rules.join(',')});xhr.open('POST','/api/tasks?'+query);xhr.setRequestHeader('Authorization','Bearer '+token);xhr.setRequestHeader('Content-Type','application/zip');xhr.timeout=1800000;xhr.upload.onprogress=e=>{if(e.lengthComputable)onprogress(Math.floor(e.loaded/e.total*100))};xhr.onerror=()=>reject(new Error('网络中断，可使用原请求重试'));xhr.ontimeout=()=>reject(new Error('提交超时，可使用原请求重试'));xhr.onload=()=>{let data;try{data=JSON.parse(xhr.responseText)}catch{return reject(new Error('服务器回复格式错误'))}if(xhr.status>=200&&xhr.status<300)resolve(data);else reject(Object.assign(new Error(typeof data.detail==='string'?data.detail:'提交失败'),{status:xhr.status}))};xhr.send(file)})}
async function uploadOne(file,options,row){const status=row.querySelector('.upload-state');const key=requestKey(file,options);let saved=pending();const id=saved[key]?.id||requestUUID();saved[key]={id,name:file.name,at:Date.now(),workspace:token.slice(0,10)};savePending(saved);try{status.textContent='上传中 0%';const result=await upload(file,options,id,p=>status.textContent='上传中 '+p+'%');saved=pending();delete saved[key];savePending(saved);status.textContent=result.reused?'复用已有任务':'任务已创建';const button=document.createElement('button');button.textContent='查看任务';button.onclick=()=>openDetail(result.task_id);row.append(button);await refresh()}catch(error){status.textContent=error.message;const button=document.createElement('button');button.textContent='重试原请求';button.onclick=async()=>{button.remove();await uploadOne(file,options,row)};row.append(button)}}
$('#start').onclick=async()=>{if(uploading)return;const options=chosen();if(!options.types.length)return notice('至少选择一种检查类型。');if(!selected.length)return notice('请先选择项目 ZIP。');uploading=true;$('#start').disabled=true;$('#upload-results').replaceChildren();const queue=selected.map(file=>{const row=document.createElement('div');row.className='upload-item';row.innerHTML=`<span>${esc(file.name)}</span><span class="upload-state">等待上传</span>`;$('#upload-results').append(row);return{file,row}});let next=0;async function lane(){while(next<queue.length){const item=queue[next++];await uploadOne(item.file,options,item.row)}}try{await Promise.all([lane(),lane()])}finally{uploading=false;$('#start').disabled=false}};
function renderTasks(){const state=$('#state-filter').value;const filtered=records.filter(t=>!state||t.state===state);$('#empty-tasks').hidden=filtered.length>0;$('#task-rows').innerHTML=filtered.map(t=>`<tr><td>${esc(t.name)}<small class="status-progress">${esc(t.id.slice(0,12))}</small></td><td>${esc(typesText(t.types))}</td><td>${badge(t.state)}${t.state==='RUNNING'?`<small class="status-progress">第 ${t.attempt} 轮 · ${esc(t.progress.stage||'准备中')}</small>`:''}</td><td>${esc(dt(t.created))}</td><td><button class="textbutton" data-task="${t.id}">${t.state==='SUCCEEDED'?'查看报告':'任务详情'}</button></td></tr>`).join('');$('#task-rows').querySelectorAll('[data-task]').forEach(b=>b.onclick=()=>openDetail(b.dataset.task));$('#count-active').textContent=records.filter(t=>['QUEUED','RUNNING'].includes(t.state)).length;$('#count-done').textContent=records.filter(t=>t.state==='SUCCEEDED').length}
async function refresh(){if(refreshBusy||!token)return;refreshBusy=true;try{records=await api('/api/tasks');renderTasks();$('#connection').textContent='已连接';$('#connection').classList.remove('connection-error');if($('#detail-dialog').open&&currentTask)await updateDetail();if($('#admin-dialog').open&&adminToken)await loadAdmin()}catch(error){$('#connection').textContent='连接中断，正在重试';$('#connection').classList.add('connection-error');if(error.status===401){$('#connection').textContent='访问凭据无效，请恢复工作空间'}}finally{refreshBusy=false}}
$('#refresh-tasks').onclick=refresh;$('#state-filter').onchange=renderTasks;
$('#find-task').onsubmit=e=>{e.preventDefault();openDetail($('#find-task-id').value.trim())};
async function openDetail(id){detailSignature='' ;currentTask=id;$('#detail-name').textContent='正在读取任务';$('#detail-content').textContent='加载中…';if(!$('#detail-dialog').open)$('#detail-dialog').showModal();$('#detail-dialog').scrollTop=0;try{await updateDetail()}catch(e){$('#detail-content').textContent=e.message}}
let detailSignature='';
const verdictNames={pass:'检查通过',fail:'检查未通过',incomplete:'检查不完整'};
function verdictHTML(task){
 const v=task.verdict||{};
 if(task.state==='SUCCEEDED'&&v.status)return `<section class="verdict verdict-${v.status}"><span class="verdict-kicker">本次检查结论</span><h3>${verdictNames[v.status]}</h3><div class="verdict-items">${v.items.map(i=>`<div><strong>${esc(i.label)}</strong><b>${verdictNames[i.status]}</b><p>${esc(i.detail)}</p></div>`).join('')}</div>${v.unnecessary||v.duplicates?`<p class="verdict-advice">整理建议：${v.unnecessary} 个可排除文件 · ${v.duplicates} 组重复内容（不影响通过判定）</p>`:''}<p class="small">通过仅表示本次所选静态检查与材料规则满足要求，不代表程序运行正确。</p></section>`;
 const title=task.state==='FAILED'?'检查未完成':task.state==='CANCELLED'?'检查已取消':task.state==='SUCCEEDED'?'正在读取检查结论':'检查进行中';
 const note=task.state==='FAILED'?'处理过程发生错误，尚不能判断项目是否通过。':task.state==='CANCELLED'?'本次检查已停止，没有最终检查结论。':task.state==='SUCCEEDED'?'正在载入报告。':'完成后会在这里显示通过情况。';
 return `<section class="verdict verdict-incomplete"><span class="verdict-kicker">本次检查结论</span><h3>${title}</h3><p>${note}</p></section>`;
}
function reportVerdict(r){const items=[];if(r.code){const issues=r.code.files.flatMap(f=>f.issues);const errors=issues.filter(i=>i.kind!=='SKIPPED').length;const skipped=issues.length-errors;items.push({label:'代码静态检查',status:errors?'fail':skipped||!r.code.file_count?'incomplete':'pass',detail:`${r.code.file_count} 个 Python 文件，${errors} 项错误，${skipped} 项未检查`})}if(r.package){const checks=r.package.checks;const missing=checks.filter(c=>!c.present).length;items.push({label:'必需材料检查',status:missing?'fail':'pass',detail:checks.length?`已找到 ${checks.length-missing} / ${checks.length} 项，缺失 ${missing} 项`:'本次未要求必需材料'})}return{status:items.some(i=>i.status==='fail')?'fail':!items.length||items.some(i=>i.status==='incomplete')?'incomplete':'pass',items,unnecessary:r.package?.unnecessary.length||0,duplicates:r.package?.duplicates.length||0}}
async function updateDetail(){
 const id=currentTask;const task=await api('/api/tasks/'+id);if(currentTask!==id)return;
 const signature=JSON.stringify(task);if(signature===detailSignature&&$('#detail-content').dataset.task===id)return;
 $('#detail-content').dataset.task=id;$('#detail-name').textContent=task.name;
 const active=['QUEUED','RUNNING'].includes(task.state);const progress=task.progress;
 $('#detail-content').innerHTML=`<div id="verdict-view">${verdictHTML(task)}</div>${task.error?`<p class="error-note">${esc(task.error)}</p>`:''}<div class="detail-actions">${active?'<button id="cancel-task" class="secondary">取消任务</button>':''}${task.state==='SUCCEEDED'?'<button class="primary" id="download-html">下载 HTML 报告</button><button class="secondary" id="download-json">下载 JSON 数据</button>':''}</div><div id="report-view"></div><details class="detail-section execution-details" ${active?'open':''}><summary>执行信息与检查配置</summary><div class="task-id">任务 ${esc(task.id)}<br>输入 SHA-256 ${esc(task.input_hash)}</div><div class="detail-grid"><div><small>任务执行状态</small>${badge(task.state)}</div><div><small>执行节点</small><strong>${esc(task.worker||'等待分配')}</strong></div><div><small>执行轮次</small><strong>${task.attempt} / 3</strong></div><div><small>处理阶段</small><strong>${task.state==='SUCCEEDED'?'检查完成':esc(progress.stage||'—')}</strong></div><div><small>本阶段进度</small><strong>${task.state==='SUCCEEDED'?'全部完成':progress.total?`${Number(progress.done)} / ${Number(progress.total)} 个文件`:'—'}</strong></div><div><small>检查器版本</small><strong>${esc(task.version)}</strong></div></div><p>${esc(typesText(task.types))}</p>${task.rules.map(r=>`<span class="rule-chip">${esc(ruleNames[r])}</span>`).join('')}</details><details class="detail-section execution-details"><summary>执行时间线</summary><ol class="timeline">${task.events.map(e=>`<li><small>${esc(dt(e.at))} · 第 ${e.attempt} 轮 · ${esc(e.kind)}</small>${esc(e.detail)}</li>`).join('')}</ol></details>`;
 if(active)$('#cancel-task').onclick=async()=>{try{const value=await api('/api/tasks/'+id+'/cancel',{method:'POST'});notice('当前状态：'+stateNames[value.state]);await refresh()}catch(e){notice(e.message)}};
 if(task.state==='SUCCEEDED'){
  $('#download-html').onclick=()=>downloadReport(id,'html');$('#download-json').onclick=()=>downloadReport(id,'json');
  $('#report-view').innerHTML='<section class="repair-panel repair-panel-empty"><h3>修正文件</h3><p>正在读取检查结果…</p></section>';
  try{
   const data=await api('/api/tasks/'+id+'/report');if(currentTask!==id)return;
   if(!task.verdict?.status)$('#verdict-view').innerHTML=verdictHTML({...task,verdict:reportVerdict(data.report)});
   const repairs=data.report.code?.repairs || [];
   $('#report-view').innerHTML=repairPanel(data.report.code)+reportHTML(data.report);
   if(repairs.length)$('#download-repair').onclick=()=>downloadReport(id,'repair');
  }catch(e){$('#report-view').textContent='详细报告暂时无法读取：'+e.message;return}
 }
 detailSignature=signature;
}
function repairPanel(code){
  const repairs=code?.repairs || [];
  if(!repairs.length){
    let reason;
    if(!code) reason='本次未选择「代码静态检查」。';
    else if(!Array.isArray(code.repairs)) reason='这份报告由旧版检查器生成。重新提交并选择「代码静态检查」可获取新版修正结果。';
    else if(!code.file_count) reason='检查范围内没有 Python 文件。';
    else if(!code.issue_count) reason='未发现需要修正的问题。';
    else reason='没有生成通过复检的修正副本。目前只会尝试补一个缺失冒号，其他问题请看下方详情。';
    return `<section class="repair-panel repair-panel-empty"><div class="repair-head"><h3>修正文件 · 暂无可下载副本</h3></div><p>${esc(reason)}</p></section>`;
  }
  const items=repairs.slice(0,10).map(edit=>`<li>${esc(edit.path)} · 第 ${edit.line} 行，第 ${edit.column} 列补 <code>:</code></li>`).join('');
  return `<section class="repair-panel"><div class="repair-head"><h3>可下载 ${repairs.length} 个修正文件</h3><button id="download-repair" type="button" class="primary">下载修正文件 ZIP</button></div><p>修正副本已通过 Python 3.11 静态复检。ZIP 只包含修正过的文件，保留原目录。上方结论对应原始提交。</p><ul>${items}</ul>${repairs.length>10?'<p>这里预览前 10 项，下载包包含全部修正副本。</p>':''}</section>`;
}
function reportHTML(r){let out=`<section class="report-section"><h3>检查报告</h3><div class="report-summary"><span><strong>${r.file_count}</strong>个文件</span><span><strong>${(r.total_bytes/1024).toFixed(1)}</strong>KB</span><span>项目根目录：${esc(r.project_root)}</span></div><p class="small">静态检查不执行代码，不证明程序逻辑或运行结果正确。为保持页面流畅，文件列表最多预览 500 项，重复组最多预览 100 组、每组 50 项；完整内容请下载报告。</p>`;if(r.warnings?.length)out+=r.warnings.map(w=>`<p class="error-note">${esc(w)}</p>`).join('');if(r.code){out+=`<h3>代码静态检查</h3><p>${r.code.file_count} 个 Python 文件 · ${r.code.lines} 行 · ${r.code.issue_count} 项问题或未检查项</p><div class="tablewrap"><table class="report-table"><thead><tr><th>文件</th><th>行数 / 结构</th><th>发现与导入</th></tr></thead><tbody>${[...r.code.files].sort((a,b)=>Number(b.issues.length>0)-Number(a.issues.length>0)).slice(0,500).map(f=>`<tr><td>${esc(f.path)}</td><td>${f.lines} 行<br>${f.classes} 类 / ${f.functions} 函数 / ${f.async_functions} 异步函数</td><td>${f.issues.length?f.issues.map(i=>`<p>${esc(i.kind)} ${i.line?'第 '+i.line+' 行':''}：${esc(i.message)}</p>`).join(''):'语法解析通过'}<p class="small">导入：${esc(f.imports.join(', ')||'无')}</p></td></tr>`).join('')}</tbody></table></div>`}if(r.package){const p=r.package;out+=`<h3>提交包体检</h3><div class="tablewrap"><table class="report-table"><tbody>${p.checks.map(c=>`<tr><td>${esc(ruleNames[c.rule])}</td><td>${c.present?'已找到':'缺失'}</td></tr>`).join('')}</tbody></table></div><details class="report-section"><summary>建议排除 ${p.unnecessary.length} 个文件</summary><pre class="tree">${esc(p.unnecessary.slice(0,500).join('\n')||'未发现虚拟环境、缓存等目录')}</pre></details><details><summary>重复内容 ${p.duplicates.length} 组</summary><pre class="tree">${esc(p.duplicates.slice(0,100).map((g,i)=>'组 '+(i+1)+'\n'+g.slice(0,50).join('\n')).join('\n\n')||'未发现重复文件')}</pre></details><details><summary>最大文件</summary><pre class="tree">${esc(p.largest.map(f=>f.path+'  '+f.size+' bytes').join('\n'))}</pre></details>`}return out+`<details class="report-section"><summary>完整文件清单</summary><pre class="tree">${esc(r.files.slice(0,500).map(f=>f.path).join('\n'))}</pre></details></section>`}
function saveBlob(blob,name){const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),2000)}
async function downloadReport(id,format){
  try{
    const response=await fetch(`/api/tasks/${id}/download/${format}`,{headers:{Authorization:'Bearer '+token}});
    if(!response.ok){const detail=await response.json().catch(()=>({}));throw new Error(detail.detail||'下载失败')}
    saveBlob(await response.blob(),format==='repair'?`Checode-${id}-fixed.zip`:`Checode-${id}.${format}`);
  }catch(e){notice(e.message)}
}
document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>$('#'+b.dataset.close).close());
$('#account-open').onclick=()=>$('#account-dialog').showModal();
$('#backup-token').onclick=()=>saveBlob(new Blob([token],{type:'text/plain'}),'Checode-workspace-key.txt');
$('#restore-account').onclick=async()=>{const candidate=$('#restore-token').value.trim();if(!candidate)return;try{await api('/api/me',{},candidate);token=candidate;localStorage.setItem('checode-token',token);$('#restore-token').value='';$('#account-status').textContent='工作空间已恢复';currentTask='';await refresh()}catch(e){$('#account-status').textContent=e.message}};
$('#admin-open').onclick=e=>{e.preventDefault();$('#admin-dialog').showModal()};
$('#admin-login').onsubmit=async e=>{e.preventDefault();adminToken=$('#admin-key').value.trim();try{await loadAdmin();$('#admin-key').value='';$('#admin-error').textContent='';for(const demo of demos){demo.panel.hidden=false;updateDemo(demo)}}catch(error){adminToken='';for(const demo of demos)demo.panel.hidden=true;$('#admin-error').textContent=error.message}};
$('#admin-dialog').addEventListener('close',()=>{adminToken='';$('#admin-content').replaceChildren();$('#admin-key').value='';for(const demo of demos){demo.panel.hidden=true;demo.result.replaceChildren()}})

const demos = ['worker-demo', 'coordinator-demo'].map(id => ({
  id, panel:$('#'+id), button:$('#'+id+'-start'), status:$('#'+id+'-status'), result:$('#'+id+'-result'), pending:false,
}));
const demoMessages = {idle:'', running:'演示进行中', passed:'验证通过 · 已用原任务编号查到最终报告', failed:'演示未通过'};
const demoEventNames = {QUEUED:'任务入队', RUNNING:'领取任务', WORKER_EXITED:'节点退出', LEASE_EXPIRED:'租约到期', SUCCEEDED:'结果已接受', COORDINATOR_STOPPED:'协调器停止', COORDINATOR_RESTARTED:'协调器已重启'};

function renderDemo(view,demo){
  view.button.disabled = demo.status === 'running';
  view.button.textContent = demo.status === 'running' ? '运行中…' : (demo.status === 'idle' ? '运行演示' : '再次演示');
  const offline = demo.status === 'running' && demo.events.at(-1)?.kind === 'COORDINATOR_STOPPED';
  view.status.textContent = demo.error || (offline ? '协调器已停止，等待恢复查询' : demoMessages[demo.status]);
  view.status.dataset.status = demo.status;
  const taskState = offline ? `暂停查询 · 最后状态 ${stateNames[demo.task_state]}` : stateNames[demo.task_state];
  const identity = demo.task_id ? `<p class="task-id">任务编号 ${esc(demo.task_id)}<br>任务状态 ${esc(taskState)}</p>` : '';
  const events = demo.events.map(event => `<li><small>${esc(dt(event.at))}</small><strong>${esc(demoEventNames[event.kind] || event.kind)}</strong><span>${esc(event.detail)}</span></li>`).join('');
  const stopped = view.id === 'worker-demo' ? '节点退出' : '协调器停止';
  const result = demo.result_hash ? `<p class="task-id">从${stopped}到完成 ${Number(demo.seconds).toFixed(2)} 秒<br>结果 SHA-256 ${esc(demo.result_hash)}</p>` : '';
  const markup = identity + (events ? `<ol class="timeline">${events}</ol>` : '') + result;
  if (view.result.innerHTML !== markup) view.result.innerHTML = markup;
}

async function updateDemo(view, start = false){
  if (view.panel.hidden || !adminToken || view.pending) return;
  const credential = adminToken;
  view.pending = true;
  if (start) view.button.disabled = true;
  try {
    const demo = await api(`/api/admin/${view.id}`, start ? {method:'POST'} : {}, credential);
    if (credential === adminToken) renderDemo(view,demo);
  } catch (error) {
    if (credential === adminToken) {
      view.status.textContent = `无法读取演示状态：${error.message}`;
      view.button.disabled = false;
    }
  } finally {
    view.pending = false;
  }
}

for(const demo of demos) demo.button.onclick = () => updateDemo(demo, true);
setInterval(() => demos.forEach(demo => updateDemo(demo)), 750);
async function loadAdmin(){const data=await api('/api/admin/overview',{},adminToken);$('#admin-content').innerHTML=`<p class="small">每 ${data.lease_seconds/3} 秒续租 · ${data.lease_seconds} 秒租约 · 历史节点保留记录</p><div class="node-list">${data.workers.map(w=>`<article class="node"><strong>${esc(w.label)}</strong><span class="${w.online?'online':'offline'}"> · ${w.online?'在线':'离线'}</span><p>${esc(w.id)}</p><p>最后心跳 ${esc(dt(w.seen))}</p><p>任务 ${esc(w.task||'空闲')}</p></article>`).join('')||'<p>还没有 Worker 注册。</p>'}</div><h3>全局任务 · 最近 200 条</h3><div class="tablewrap"><table><thead><tr><th>文件</th><th>状态</th><th>轮次</th><th>节点</th></tr></thead><tbody>${data.tasks.map(t=>`<tr><td>${esc(t.name)}<small class="status-progress">${esc(t.id)}</small></td><td>${badge(t.state)}</td><td>${t.attempt}</td><td>${esc(t.worker||'—')}</td></tr>`).join('')}</tbody></table></div>`}
async function boot(){try{if(!token){const session=await api('/api/session',{method:'POST'},'');token=session.token;localStorage.setItem('checode-token',token)}await api('/api/me');await refresh();let count=0;for(const [key,item] of Object.entries(pending())){if(item.workspace!==token.slice(0,10))continue;try{await api('/api/requests/'+encodeURIComponent(item.id));const saved=pending();delete saved[key];savePending(saved);count++}catch(e){if(e.status===404)notice('有待确认的上传：重新选择原文件和选项可重试原请求。')}}if(count)notice('已找回 '+count+' 个提交成功但尚未确认的任务');await refresh()}catch(e){$('#connection').textContent=e.message;notice('连接未完成，请刷新页面重试：'+e.message)}}
boot();setInterval(()=>{if(!document.hidden)refresh()},2500);
