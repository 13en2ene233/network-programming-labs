import {zoomOptions} from './chart-zoom.js';
import {createPager} from './pagination.js';
import {bindFavorites} from './favorite-controls.js';
import {$,esc,number,api,error,clearError,showJSON,table} from './common.js';
let page=1,current={},series={},listing={},generation=0,loading=false,dataRevision=null,checkingRevision=false;
const bossSource='boss_zhipin_research';
const selectedSource=()=>current.source||'mohrss';
function showSource(){const boss=selectedSource()===bossSource;
 $('source-label').textContent=boss?'BOSS 直聘 · 本地测试样本':'中国公共招聘网 · 本地真实样本';
 $('source-footer').textContent=boss?'来源：BOSS 直聘 · 人工登录后采集的测试样本':'来源：中国公共招聘网 · 有限采集的脱敏岗位样本';
 $('source-note').textContent=boss?'当前只展示 BOSS 测试来源。职业类别和工作性质未提供；薪资按已确认格式解析，未知格式不纳入统计。':'薪资仅为招聘下限，不代表实际工资；地区保留原始层级，未知字段不补造。';
}
const pager=createPager($('previous'),$('next'),target=>{if(!loading){page=target;load(false);}});
const charts={};const kinds=['regions','categories','salary'];
const palette=['#cf4434','#247aad','#3b8d70','#758d9b','#c98c45'];
for(const kind of kinds){charts[kind]=echarts.init($(kind),null,{renderer:'svg'});charts[kind].on('click',event=>{if(event.componentType==='series'&&!loading)filterFromChart(kind,event.name);});}
const chartFields={regions:['region'],categories:['job_category'],salary:['salary_bucket']};
function updateChartControls(kind){
 const hasData=Boolean(series[kind]?.items.length);
 document.querySelectorAll(`[data-chart-kind="${kind}"]`).forEach(b=>{
  b.disabled=loading||!hasData||(b.dataset.chartAction==='clear'&&!chartFields[kind].some(key=>current[key]));
 });

}
for(const kind of kinds){
 charts[kind].on('datazoom',()=>updateChartControls(kind));
}
document.querySelectorAll('[data-chart-action]').forEach(button=>button.onclick=()=>{
 const kind=button.dataset.chartKind,action=button.dataset.chartAction;
 if(loading||!series[kind]?.items.length)return;
 const chart=charts[kind],zoom=chart.getOption().dataZoom[0];
 if(action==='clear'){
  chartFields[kind].forEach(key=>delete current[key]);page=1;syncForm();load();return;
 }

 if(action==='reset'){chart.dispatchAction({type:'dataZoom',start:0,end:100});return;}
 const center=((zoom.start??0)+(zoom.end??100))/2;
 const width=Math.min(100,Math.max(100/Math.max(1,series[kind].items.length-1),((zoom.end??100)-(zoom.start??0))*(action==='in'?.5:2)));
 const start=Math.max(0,Math.min(100-width,center-width/2));
 chart.dispatchAction({type:'dataZoom',start,end:start+width});
});
window.addEventListener('resize',()=>Object.values(charts).forEach(c=>c.resize()));
const params=()=>new URLSearchParams({...current,page,page_size:20});
function modal(title,data){$('dialog-actions').innerHTML='';$('description-panel').classList.add('hidden');showJSON(title,data);}
function chartOption(kind,items){
 const names=items.map(r=>String(r.name)),values=items.map(r=>r.value);
 const animate=!matchMedia('(prefers-reduced-motion: reduce)').matches;
 const axis={axisLine:{lineStyle:{color:'#9b9d99'}},axisTick:{show:false},axisLabel:{color:'#596064',fontSize:11},splitLine:{lineStyle:{color:'#deddd7'}}};
 const common={dataZoom:zoomOptions(kind,items.length),animation:animate,animationDuration:850,animationEasing:'cubicOut',animationDelay:idx=>idx*34,color:palette,aria:{enabled:true},tooltip:{trigger:'axis',backgroundColor:'#fffdf8',borderColor:'#b9b8b2',textStyle:{color:'#101820'}},grid:{left:58,right:24,bottom:70,top:24},xAxis:{...axis,type:'category',data:names},yAxis:{...axis,type:'value'}};
 if(!items.length)return {...common,aria:{enabled:false},title:{text:kind==='categories'&&selectedSource()===bossSource?'此来源未提供职业类别':'暂无统计数据',left:'center',top:'middle',textStyle:{color:'#7a7974',fontSize:13,fontWeight:'normal'}},series:[]};
 if(kind==='categories')return {...common,grid:{left:86,right:34,bottom:20,top:12},xAxis:{...axis,type:'value',axisLabel:{show:false}},yAxis:{...axis,type:'category',data:names,inverse:true,axisLabel:{...axis.axisLabel,width:70,overflow:'truncate'}},series:[{type:'bar',data:values,barMaxWidth:14,itemStyle:{color:params=>palette[Math.min(params.dataIndex,palette.length-1)]},showBackground:true,backgroundStyle:{color:'#e2e4e1'}}]};
 return {...common,series:[{type:'bar',data:values,barMaxWidth:42,itemStyle:{color:params=>kind==='salary'?'#247aad':params.dataIndex===0?'#cf4434':'#247aad'}}]};
}
function renderCharts(){for(const kind of kinds){if(!series[kind].items.length)charts[kind].clear();charts[kind].setOption(chartOption(kind,series[kind].items),true);updateChartControls(kind);}
 for(const [kind,label] of [['regions','region'],['categories','job_category']]){$(kind+'-links').innerHTML=series[kind].items.slice(0,20).map(r=>`<button class="link-button" data-name="${esc(r.name)}">${esc(r.name)}</button>`).join('');$(kind+'-links').querySelectorAll('button').forEach(b=>b.onclick=()=>filterFromChart(kind,b.dataset.name));}}
async function load(all=true){const token=++generation;loading=true;showSource();document.querySelectorAll('[data-chart-action]').forEach(b=>b.disabled=true);pager.update(page,listing.total||0,true);clearError();$('filter-status').textContent='正在查询…';$('search').disabled=true;$('previous').disabled=true;$('next').disabled=true;
 try{const query=params().toString();
  const results=await Promise.all([api('/api/jobs?'+query),...(all?[api('/api/stats/summary?'+query),...kinds.map(k=>api('/api/stats/'+k+'?'+query))]:[])]);
  if(token!==generation)return;listing=results[0];renderJobs();
  bindFavorites($('jobs-table')).catch(error);
  if(all){const summary=results[1];const values=[['岗位总数',number(summary.total_jobs)],['薪资下限中位数 / 元',number(summary.median_salary_min)],['热门地区',summary.top_region||'暂无'],['热门职业类别',summary.top_category||(selectedSource()===bossSource?'未提供':'暂无')]];$('kpis').innerHTML=values.map(([key,value])=>`<div class="kpi"><span>${esc(key)}</span><b>${esc(value)}</b></div>`).join('');kinds.forEach((k,i)=>series[k]=results[i+2]);renderCharts();}
  const filterCount=Object.keys(current).filter(key=>key!=='source').length;
  $('filter-status').textContent=filterCount?`已应用 ${filterCount} 个筛选条件`:'当前显示该来源全部已入库岗位';
 }catch(e){if(token===generation){error(e);$('filter-status').textContent='查询失败，请检查筛选条件或服务状态';}}finally{if(token===generation){loading=false;kinds.forEach(updateChartControls);pager.update(page,listing.total||0);$('search').disabled=false;}}}
function renderJobs(){const boss=selectedSource()===bossSource;$('jobs-table').innerHTML=table(['岗位 / 公司','地区','薪资下限 / 元',boss?'学历 · 经验':'学历 · 工作性质','职业类别','详情'],listing.items.map(j=>[`<strong>${esc(j.title)}</strong><br><small>${esc(j.company)}</small>`,esc(j.region_name),j.salary_valid?`${number(j.salary_min)} 元以上<br><small>${boss?esc(j.salary_raw):'仅薪资下限'}</small>`:'暂无<br><small>未纳入薪资统计</small>',`${esc(j.education)||'未提供'} · ${esc(boss?j.experience_level:j.job_type)||'未提供'}`,esc(j.job_category)||'未提供',`<button data-job="${j.id}">详情与追溯</button> <button data-favorite="${j.id}">☆ 收藏</button>`]));
 $('jobs-table').querySelectorAll('[data-job]').forEach(b=>b.onclick=()=>detail(b.dataset.job).catch(error));$('job-total').textContent=`共 ${number(listing.total)} 个岗位`;$('page-label').textContent=`${page} / ${Math.max(1,Math.ceil(listing.total/20))}`;$('previous').disabled=page===1;$('next').disabled=page*20>=listing.total;}
async function detail(id){const [job,trace]=await Promise.all([api('/api/jobs/'+id),api('/api/jobs/'+id+'/raw')]);modal(job.title,job);const sourceLink=$('job-source-link');sourceLink.replaceChildren();if(trace.original_job_url){const url=new URL(trace.original_job_url);if(['http:','https:'].includes(url.protocol)){sourceLink.append('岗位原始网页：');const link=document.createElement('a');link.href=url.href;link.textContent=url.href;link.target='_blank';link.rel='noopener noreferrer';link.style.overflowWrap='anywhere';sourceLink.append(link);}}if(!sourceLink.childNodes.length)sourceLink.textContent='岗位原始网页：暂无已确认的网址';$('description-panel').classList.remove('hidden');$('description-text').textContent=job.description||'当前安全快照未保留可用描述，尚未补采。';$('description-meta').textContent=(job.description_source==='list'?'来源：网站列表 · ':'')+({complete:'已与同岗位详情文本核对一致',partial:'仅有描述摘要',unverified:'真实文本，完整性尚未验证',missing:'缺少描述',pending_review:'描述待人工核查，暂不公开'}[job.description_status]||'缺少描述');$('dialog-actions').innerHTML=`<button id="raw-trace" class="primary">追溯原始记录</button>`;$('raw-trace').onclick=async()=>{try{const data=await api('/api/jobs/'+id+'/raw');$('description-panel').classList.add('hidden');$('dialog-title').textContent='岗位 → 原始记录 → 请求 → 批次 → 来源';$('dialog-body').textContent=JSON.stringify(data,null,2);$('dialog-actions').innerHTML=`<a class="button" href="/api/trace/requests/${data.raw_request.id}/file" target="_blank">查看脱敏字段快照 JSON ↗</a>${data.description_evidence ? `<a class="button" href="/api/trace/requests/${data.description_evidence.raw_request.id}/file" target="_blank">查看描述安全快照 ↗</a>` : ""}${data.original_job_url ? `<a class="button" href="${esc(data.original_job_url)}" target="_blank" rel="noopener">访问来源平台原岗位 ↗</a>` : ""}`;}catch(e){error(e);}};}
function syncForm(){for(const el of $('filters').elements){if(el.name)el.value=current[el.name]||'';}}
function filterFromChart(kind,name){if(kind==='regions')current.region=name;if(kind==='categories')current.job_category=name;if(kind==='salary')current.salary_bucket=name;page=1;syncForm();load();}
$('filters').onsubmit=e=>{e.preventDefault();current=Object.fromEntries([...new FormData(e.target)].filter(([key,value])=>value!==''));page=1;load();};
$('filters').onreset=()=>{setTimeout(async()=>{current={};page=1;dataRevision=null;await refreshOptions();load();},0);};
document.querySelectorAll('[data-evidence]').forEach(b=>b.onclick=()=>{const kind=b.dataset.evidence;if(!series[kind])return;modal('分析依据 · 实际 SQL 与结果',{api:'/api/stats/'+kind+'?'+params(),...series[kind]});$('dialog-actions').innerHTML='<button id="to-jobs">查看对应岗位列表</button>';$('to-jobs').onclick=()=>{$('dialog').close();$('job-list').scrollIntoView({behavior:'smooth'});};});
$('list-evidence').onclick=()=>modal('当前岗位列表 SQL',listing.evidence);
async function refreshOptions(){const options=await api('/api/options?source='+encodeURIComponent(selectedSource()));
 for(const [name,items] of [['region',options.regions],['job_category',options.categories],['education',options.educations],['job_type',options.job_types]]){
  const select=document.querySelector(`#filters [name="${name}"]`);
  while(select.options.length>1)select.remove(1);
  for(const value of items)select.add(new Option(value,value));
 }
}
$('source').onchange=async()=>{current={source:$('source').value};page=1;dataRevision=null;syncForm();try{await refreshOptions();await load();}catch(e){error(e);}};
try{await refreshOptions();await load();}catch(e){error(e);}

// Observe committed local data only; this endpoint never starts collection.
setInterval(async()=>{
 if(document.hidden||loading||checkingRevision||$('dialog').open)return;
 checkingRevision=true;
 try{
  const next=JSON.stringify(await api('/api/stats/revision?source='+encodeURIComponent(selectedSource())));
  if(dataRevision!==null&&next!==dataRevision){await load();}
  dataRevision=next;
 }catch(_){/* Existing explicit queries show connection errors. */}
 finally{checkingRevision=false;}
},5000);
