import {$,esc,number,api,error,clearError,showJSON,table} from './common.js';
let control={};
let overview={},view='collection',page=1,selected='',loading=false,wasActive=false,recordsGeneration=0;
const kpi=(name,value)=>`<div class="kpi"><span>${esc(name)}</span><b>${esc(number(value))}</b></div>`;
const bossFailureText=reason=>({
 ConnectionError:'专用浏览器连接失败：请先双击启动BOSS专用浏览器.bat，并保持窗口打开',
 login_required:'采集页面跳转到了登录页：请在专用浏览器自行登录后再操作',
 page_navigation_failed:'浏览器页面导航失败，未开始读取岗位',
 list_response_not_captured:'25秒内未捕获到有效岗位JSON：请在专用浏览器确认登录、正常验证及列表是否能显示',
 invalid_response:'未获得可解析的岗位响应（历史记录可能包含等待超时）',
 cancelled_after_stop:'其他任务失败后取消',
 cancelled_after_batch_stop:'同组其他任务异常后停止，已入库页面保留',
 pagination_metadata_mismatch:'实际返回页码与目标页码不同，已停止',
 access_restriction_stop:'网站返回访问限制，已停止，请勿重复尝试',
 login_or_access_restriction_stop:'需要登录、验证或存在访问限制，已停止'
 ,browser_not_visible:'专用浏览器标签页处于隐藏状态，已停止；请恢复浏览器窗口并保持采集标签页可见，不要切换标签页。'
 ,request_page_unconfirmed:'无法确认响应对应的分页请求，已停止；保留证据，检查后可结束这组未完成搜索。'
 ,resume_page_changed:'恢复校验发现岗位ID与历史页面不同，已停止。原搜索断点不再可靠，需要检查结果变化，不能直接跳过校验继续。'
}[reason]||reason);
async function refreshBoss(){
 try{
  const data=await api('/api/admin/boss/status');
  const campaign=await api('/api/admin/boss/campaign');
  $('boss-campaign-start').disabled=!!data.task.active||['running','stopped'].includes(campaign.status);
  $('boss-campaign-pause').disabled=campaign.status!=='running'||!data.task.active;
  $('boss-campaign-resume').disabled=!!data.task.active||campaign.status!=='paused';
  const recoverable=['list_response_not_captured','cancelled_after_batch_stop'].includes(campaign.reason);
  $('boss-campaign-recover').disabled=!!data.task.active||campaign.status!=='stopped'||!recoverable;
  $('boss-campaign-recover').title=recoverable?'人工确认浏览器正常后尝试恢复':'此停止原因不支持超时恢复，请先检查停止原因';
  $('boss-campaign-next-group').disabled=!!data.task.active||campaign.status!=='stopped'||!['resume_page_changed','request_page_unconfirmed'].includes(campaign.reason);
  const statusName={running:'正在采集',stopped:'已停止',paused:'已暂停',completed:'已完成'};
  $('boss-campaign-status').textContent=`${statusName[campaign.status]||'尚未开始'} · 搜索进度 ${campaign.next_search||0}/${campaign.total_searches||0}（完成 ${campaign.completed_searches||0}，放弃 ${campaign.abandoned_searches||0}） · ${bossFailureText(campaign.reason)||'请保持专用浏览器登录及打开'}${(campaign.current_searches||[]).length?' · 当前：'+campaign.current_searches.map(s=>s.keyword+'/'+s.city).join('，'):''}`;
  $('boss-campaign-status').classList.toggle('error',campaign.status==='stopped');
  $('boss-campaign-kpis').innerHTML=kpi('数据库唯一BOSS岗位',campaign.unique_jobs)+kpi('距离50,000还差',campaign.remaining)+kpi('累计成功页',campaign.success_pages)+kpi('本任务原始记录',campaign.raw_records)+kpi('本任务新增岗位',campaign.inserted_count)+kpi('更新岗位',campaign.updated_count)+kpi('跳过重复',campaign.skipped_count);
  const run=data.latest_run;
  $('boss-research-form').querySelector('button').disabled=!!data.task.active;
  $('boss-batch-form').querySelector('button').disabled=!!data.task.active;
  $('boss-batch-progress').innerHTML=(data.batch_runs||[]).length?table(
   ['关键词 / 城市','状态','成功页 / 上限','原始记录','新增 / 更新 / 跳过','原因'],
   data.batch_runs.map(item=>[esc(`${item.keyword||'未指定'} / ${item.city||'网站默认'}`),esc(item.status),
    `${item.success_pages} / ${item.max_pages}`,number(item.raw_count),
    `${item.inserted} / ${item.updated} / ${item.skipped}`,esc(bossFailureText(item.error)||'—')])):'';
  const failures=(data.failures||[]).map(item=>`第${item.page}页：${bossFailureText(item.reason)}`).join('；');
  const searchLabel=run?`搜索词：${run.config.keyword||'未指定'}${run.config.keyword_from_city?'（由城市自动填入）':''} · 地区：${run.config.city||'网站默认'}`:'';
  $('boss-research-status').textContent=run?`批次 ${run.id} · ${run.status} · ${searchLabel} · 并发 ${run.config.concurrency||1} · ${failures||bossFailureText(run.error)||'已保存安全岗位快照；HTTP耗时无法由浏览器旁听准确测量'}`:'尚无 BOSS 小样本测试批次；需先启动专用浏览器并手动登录。';
  $('boss-research-kpis').innerHTML=run?kpi('测试成功页',run.success_pages)+kpi('本地安全原始记录',run.raw_record_count)+kpi('独立来源岗位',data.jobs):'';
  $('boss-research-jobs').innerHTML=table(['岗位','公司','原始薪资','追溯'],(data.sample_jobs||[]).map(job=>[esc(job.title),esc(job.company),esc(job.salary_raw),`<button data-boss-raw="${job.raw_record_id}">原始记录</button>`]));
  $('boss-research-jobs').querySelectorAll('[data-boss-raw]').forEach(button=>button.onclick=async()=>{try{showJSON('BOSS 安全记录追溯',await api('/api/admin/raw-records/'+button.dataset.bossRaw));}catch(e){error(e);}});
 }catch(e){error(e);}
}
for(const [id,path] of [['boss-campaign-start','/api/admin/boss/campaign'],['boss-campaign-resume','/api/admin/boss/campaign?resume=true'],['boss-campaign-pause','/api/admin/boss/campaign/pause'],['boss-campaign-recover','/api/admin/boss/campaign/recover'],['boss-campaign-next-group','/api/admin/boss/campaign/continue-next-group']]){
 $(id).onclick=async()=>{
  const button=$(id),label=button.textContent;
  button.disabled=true;button.textContent='正在提交…';
  const feedback=$('boss-campaign-feedback');
  feedback.textContent='正在提交，请稍候…';feedback.classList.remove('error');
  try{
   await api(path,{method:'POST',body:'{}',headers:{'Content-Type':'application/json'}});
   feedback.textContent='后台已接受操作，正在处理；下方进度每秒更新。';
   await refresh();await refreshBoss();
  }catch(e){feedback.textContent=`操作未执行：${e.message||e}`;feedback.classList.add('error');await refreshBoss();}
  finally{button.textContent=label;}
 };
}
async function refresh(){
 if(loading)return;loading=true;
 try{
  overview=await api('/api/admin/overview');
  const ids=overview.runs.map(r=>r.id);
  if(!selected||!ids.includes(selected))selected=ids[0]||'';
  if(overview.task.active&&overview.task.action==='采集')selected=ids[0]||selected;
  if($('run-select').innerHTML!==ids.map(id=>`<option value="${esc(id)}">${esc(id)}</option>`).join(''))$('run-select').innerHTML=ids.map(id=>`<option value="${esc(id)}">${esc(id)}</option>`).join('');
  $('run-select').value=selected;
  const active=overview.task.active||overview.runs.some(r=>r.status==='running')||(overview.imports||[]).some(r=>r.status==='running');
  $('task-state').textContent=active?`${overview.task.action||'受控批次'}进行中 · 每秒刷新`:'就绪 · 所有数据来自真实运行';
  ['import','reimport'].forEach(id=>$(id).disabled=active);
  if(overview.task.error)error(new Error(overview.task.error));
  const run=overview.runs.find(r=>r.id===selected);
  control=await api('/api/admin/mohrss/control');
  $('mohrss-collect').disabled=!control.can_start||control.empty_recovery_available;
  $('mohrss-resume').disabled=!control.can_start;
  $('mohrss-pause').disabled=!control.active||control.pause_requested;
  $('mohrss-next-stage').disabled=control.active||!control.stage_reached||!control.next_target||control.blocked;
  ['mohrss-collect','mohrss-resume'].forEach(id=>$(id).title=control.empty_recovery_available?'仅重试当前失败页一次；再次异常会停止':control.blocked?'采集异常尚未核查，暂不可恢复':control.active?'采集正在进行':control.stage_reached?'当前阶段目标已达到':'');
  $('mohrss-next-stage').textContent=control.next_target?`确认下一阶段：${number(control.next_target)}`:'已到最终目标';
  $('formal-progress').innerHTML=kpi('当前阶段目标',control.stage_target)+kpi('最终目标',control.final_target)+kpi('当前 / 下一请求页',control.current_page)+kpi('并发上限',control.concurrency_limit)+kpi('请求间隔 / 秒',control.request_interval_seconds)+kpi('阶段新增',control.inserted_count)+kpi('阶段更新',control.updated_count)+kpi('已有安全描述',control.described_jobs)+kpi('描述待核查记录',control.privacy_pending_records)+kpi('质量事件',control.quality_events);
  $('mohrss-resume').textContent=control.empty_recovery_available?'确认后重试失败页（仅一次）':'恢复当前阶段';
  const stopReason=control.error==='pagination_metadata_mismatch'?(control.empty_recovery_available?'网站返回空列表及零总量，可人工确认后重试失败页一次':'网站返回的分页信息异常，需核查后才能恢复'):control.error;
  $('formal-note').textContent=`${control.pause_requested&&control.active?'暂停请求已登记，等待已发出的请求结束':control.active?'有界并发、低频采集中':control.stage_reached?'本阶段已达到目标，等待下一阶段确认':'已暂停'} · 描述覆盖率 ${(100*control.description_coverage).toFixed(1)}% · 网络成功 ${control.success_pages} 页 / 失败 ${control.failed_pages} 页 · 离线审核接纳 ${control.offline_accepted_pages} 页${stopReason?' · 停止原因：'+stopReason:''}${control.blocked&&!control.empty_recovery_available?' · 采集按钮已保护性锁定，现有数据仍可查询和导入':''}`;
  if(run){
   if(run.total_pages){$('progress').value=100*run.processed_pages/run.total_pages;}else if(run.status==='running'||run.status==='pending'){$('progress').removeAttribute('value');}else{$('progress').value=0;}
   $('run-kpis').innerHTML=kpi('已处理页',run.processed_pages)+kpi('成功页',run.success_pages)+kpi('失败页',run.failed_pages)+kpi('原始记录',run.raw_record_count);
   $('run-meta').textContent=`${run.config?.endpoint_url} · ${run.status} · ${run.config?.mode==='mohrss_unique_campaign'?'唯一岗位分阶段采集':run.config?.mode==='mohrss_depth_diagnostic'?'六页深分页诊断':run.config?.mode==='mohrss_stage3b2'?'Stage 3B-2 受控网络采集':run.config?.mode==='mohrss_stage2'?'Stage 2 网络采集':run.config?.mode==='description_supplement'?'描述补充证据':'历史脱敏样本'} · ${run.started_at} UTC · ${run.error||run.config?.evidence_note||''}`;
  }else{$('run-meta').textContent='尚未登记本地样本，请运行离线样本导入脚本。';}
  renderImports();renderBenchmarks();
  const cumulative=await api('/api/admin/mohrss/progress'+(selected?'?run_id='+encodeURIComponent(selected):''));
  $('unique-progress').innerHTML=kpi('累计接纳页快照（含离线审核）',cumulative.successful_page_snapshots)+kpi('累计原始岗位记录',cumulative.cumulative_raw_records)+kpi('当前批次唯一岗位',cumulative.batch_unique_ids)+kpi('本批与历史重复岗位',cumulative.historical_duplicate_ids)+kpi('数据库唯一真实岗位',cumulative.database_unique_jobs)+kpi('距离100,000条还差',cumulative.remaining_to_100000);
  $('unique-progress-note').textContent=`成功页码去重 ${number(cumulative.successful_page_positions)} 页，连续成功至第 ${number(cumulative.continuous_success_through)} 页。当前阶段目标 ${number(cumulative.stage_target)} 个唯一岗位，还差 ${number(cumulative.remaining_to_stage)} 个；达到后暂停，下一阶段需要确认。原始快照和网站声明总量不等于唯一岗位数。`;
  if(['requests','raw-records','quality'].includes(view)&&(active||wasActive))await renderRecords();
  wasActive=active;
 }catch(e){error(e);}finally{loading=false;}
}
function renderImports(){
 const runs=(overview.imports||[]).filter(x=>x.collection_run_id===selected);
 $('imports-table').innerHTML=table(['导入批次','状态','新增','更新','跳过','拒绝','详情'],runs.map(r=>[esc(r.id),esc(r.status),number(r.inserted_count),number(r.updated_count),number(r.skipped_count),number(r.rejected_count),`<button data-import="${esc(r.id)}">统计对比</button>`]));
 const last=runs[0];
 $('import-summary').innerHTML=last?`<div class="kpis">${kpi('导入前岗位',last.before_job_count)}${kpi('导入后岗位',last.after_job_count)}${kpi('新增',last.inserted_count)}${kpi('拒绝',last.rejected_count)}</div>`:'';
 $('imports-table').querySelectorAll('[data-import]').forEach(b=>b.onclick=()=>showJSON('导入结果与关键统计',runs.find(r=>r.id===b.dataset.import)));
}
function renderBenchmarks(){
 const runs=overview.benchmarks||[];
 $('benchmark-results').innerHTML=table(['实验','状态','数据量','优化前均值 ms','优化后均值 ms','结果'],runs.map(r=>[esc(r.id),esc(r.status),number(r.result?.row_count),number(r.result?.before?.mean_ms),number(r.result?.after?.mean_ms),`<button data-benchmark="${esc(r.id)}">EXPLAIN / 全部样本</button>`]));
 $('benchmark-results').querySelectorAll('[data-benchmark]').forEach(b=>b.onclick=()=>showJSON('真实性能实验结果',runs.find(r=>r.id===b.dataset.benchmark)));
}
async function renderRecords(){
 const token=++recordsGeneration,requestedView=view,requestedRun=selected,requestedPage=page;
 if(!selected){$('records-table').textContent='请先采集数据';return;}
 const quality=view==='quality'?await api('/api/admin/quality-summary?run_id='+encodeURIComponent(selected)):null;
 $('quality-summary').innerHTML=view==='quality'&&quality?`<p class="muted">受影响记录按原始记录去重；同一记录可有多个事件。字段覆盖限制不计为脏数据。</p><div class="kpis">${kpi('质量问题影响记录',quality.affected_records)}${kpi('质量事件',quality.quality_event_count)}${kpi('数据源字段限制',quality.source_limitation_events)}${kpi('快照未保存',quality.snapshot_omission_events)}</div>`:'';
 const params=new URLSearchParams({run_id:selected,page,page_size:20});
 if(view==='requests')params.set('failures',$('failures').checked);
 if(view==='quality'){params.set('include_normalized',$('normalized').checked);if($('quality-category').value)params.set('category',$('quality-category').value);}
 const data=await api(`/api/admin/${view}?${params}`);
 if(token!==recordsGeneration||view!==requestedView||selected!==requestedRun||page!==requestedPage)return;
 let headers,rows;
 if(view==='requests'){headers=['页码','HTTP','耗时 ms','尝试次数','状态 / 原因','证据'];rows=data.items.map(r=>[r.page,esc(r.evidence_kind==='offline_review'?r.http_status+'（历史）':r.http_status),r.evidence_kind==='offline_review'?'—':number(r.elapsed_ms),r.evidence_kind==='offline_review'?'未发新请求':r.retry_count+1,esc(r.evidence_kind==='offline_review'?'离线审核接纳':r.success?'成功':r.failure_reason+(r.retry_exhausted?' / retry_exhausted':'')),`<button data-evidence="${r.id}">请求摘要</button>`]);}
 if(view==='raw-records'){headers=['原始记录 ID','源岗位 ID','原始地区','原始薪资','追溯'];rows=data.items.map(r=>[r.id,esc(r.source_job_id),esc(r.raw_json.aab302),esc(r.raw_json.acb241),`<button data-raw="${r.id}">原始记录与来源</button>`]);}
 if(view==='quality'){headers=['原始 ID','字段','问题','原值 → 清洗后','处理动作'];rows=data.items.map(r=>[`<button data-raw="${r.raw_record_id}">${r.raw_record_id}</button>`,esc(r.field_name),esc(r.issue_type),esc(JSON.stringify(r.original_value))+' → '+esc(JSON.stringify(r.cleaned_value)),esc(r.action)]);}
 $('records-table').innerHTML=table(headers,rows);
 $('records-table').querySelectorAll('[data-raw]').forEach(b=>b.onclick=async()=>{try{showJSON('原始记录完整追溯',await api('/api/admin/raw-records/'+b.dataset.raw));}catch(e){error(e);}});
 $('records-table').querySelectorAll('[data-evidence]').forEach(b=>b.onclick=()=>showJSON('真实请求摘要',data.items.find(r=>String(r.id)===b.dataset.evidence)));
 $('page-label').textContent=`第 ${page} 页 / ${Math.max(1,Math.ceil(data.total/20))} 页 · 共 ${number(data.total)} 条`;
 $('previous').disabled=page===1;$('next').disabled=page*20>=data.total;
}
async function switchView(next){view=next;$('quality-type-option').classList.toggle('hidden',view!=='quality');page=1;$('records-table').textContent='正在加载…';document.querySelectorAll('.view').forEach(el=>el.classList.add('hidden'));document.querySelectorAll('#nav button').forEach(b=>b.classList.toggle('active',b.dataset.view===view));
 if(['requests','raw-records','quality'].includes(view)){$('records-view').classList.remove('hidden');$('records-title').textContent={requests:'请求与失败记录','raw-records':'未经ETL的脱敏岗位快照',quality:'数据质量与字段转换'}[view];$('failure-option').classList.toggle('hidden',view!=='requests');$('normalized-option').classList.toggle('hidden',view!=='quality');$('quality-type-option').classList.toggle('hidden',view!=='quality');await renderRecords();}else{$(view).classList.remove('hidden');}}
document.querySelectorAll('#nav button').forEach(b=>b.onclick=()=>switchView(b.dataset.view).catch(error));
$('run-select').onchange=()=>{selected=$('run-select').value;refresh();switchView(view).catch(error);};
$('previous').onclick=()=>{page--;renderRecords().catch(error);};$('next').onclick=()=>{page++;renderRecords().catch(error);};
['failures','normalized','quality-category'].forEach(id=>$(id).onchange=()=>{page=1;renderRecords().catch(error);});
async function action(path,body){clearError();try{await api(path,{method:'POST',...(body?{body:JSON.stringify(body),headers:{'Content-Type':'application/json'}}:{})});await refresh();}catch(e){error(e);}}
['import','reimport'].forEach(id=>$(id).onclick=()=>selected?action('/api/admin/import/'+selected):error(new Error('请先登记本地样本')));
$('open-imports').onclick=()=>switchView('imports').catch(error);
function confirmCollection(){
 const confirmation=`确认采集到${control.stage_target}个唯一真实岗位`;
 if(confirm(`${confirmation}？将跳过已成功页面，达到目标或遇到访问限制后停止。`))action('/api/admin/mohrss/resume/'+control.run_id,{confirmation});
}
$('mohrss-collect').onclick=confirmCollection;
$('mohrss-resume').onclick=confirmCollection;
$('mohrss-pause').onclick=()=>action('/api/admin/mohrss/pause/'+control.run_id);
$('mohrss-next-stage').onclick=()=>{
 const confirmation=`确认推进到${control.next_target}个唯一真实岗位`;
 if(confirm(`${confirmation}？此操作只批准该阶段，仍需点击开始。`))action('/api/admin/mohrss/confirm-stage',{target:control.next_target,confirmation});
};
$('boss-keyword-select').onchange=()=>{
 $('boss-keyword').value=$('boss-keyword-select').value;
};
$('boss-batch-keywords').innerHTML=Array.from($('boss-keyword-select').options).filter(option=>option.value)
 .map(option=>`<option value="${esc(option.value)}"></option>`).join('');
$('boss-batch-form').onsubmit=async event=>{
 event.preventDefault();
 const searches=Array.from(document.querySelectorAll('[data-boss-search-row]'))
  .filter(row=>row.querySelector('[data-enabled]').checked)
  .map(row=>({keyword:row.querySelector('[data-keyword]').value.trim(),city:row.querySelector('[data-city]').value.trim(),max_pages:Number(row.querySelector('[data-pages]').value)}));
 if(!searches.length){error(new Error('请至少选择一组搜索任务'));return;}
 await action('/api/admin/boss/batch',{searches,workers:Number($('boss-batch-workers').value)});
 await refreshBoss();
};
$('boss-keyword').oninput=()=>{
 const value=$('boss-keyword').value.trim();
 const choices=Array.from($('boss-keyword-select').options);
 $('boss-keyword-select').value=choices.some(option=>option.value===value)?value:'';
};
$('boss-research-form').onsubmit=async event=>{
 event.preventDefault();
 const body={keyword:$('boss-keyword').value.trim(),city:$('boss-city').value.trim(),max_pages:Number($('boss-pages').value),concurrency:Number($('boss-concurrency').value)};
 await action('/api/admin/boss/collect',body);
 await refreshBoss();
};
async function source(){try{const data=await api('/api/admin/source');$('source-summary').innerHTML=kpi('网站最近快照宣称总岗位',data.declared_total)+kpi('累计原始记录（含历史重复快照）',data.local_raw_count)+kpi('本地唯一岗位',data.local_job_count);$('source-status').textContent=`${data.name} · ${data.domain} · 总量快照日期 ${data.snapshot_date||'未登记'} · ${data.phase_note||'通用联网入口关闭'}`;}catch(e){error(e);}}
await refresh();await source();await refreshBoss();setInterval(async()=>{await refresh();await source();await refreshBoss();},1000);

