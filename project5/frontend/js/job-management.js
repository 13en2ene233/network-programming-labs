import {$,esc,number,api,error,clearError,table} from './common.js';
import {createPager} from './pagination.js';
let page=1,filters={},items=[],total=0,selected=new Set(),busy=false;
const pager=createPager($('manage-prev'),$('manage-next'),target=>{if(!busy){page=target;load();}});
function selection(){
 $('manage-delete').disabled=busy||!selected.size;
 $('manage-delete').textContent=`删除所选（${selected.size}）`;
 $('manage-all').disabled=busy||!items.length;
 $('manage-all').checked=items.length>0&&selected.size===items.length;
 $('manage-all').indeterminate=selected.size>0&&selected.size<items.length;
 $('manage-table').querySelectorAll('button,input').forEach(el=>el.disabled=busy);
 Array.from($('manage-search').elements).forEach(el=>el.disabled=busy);
 pager.update(page,total,busy);
}
async function load(){
 if(busy)return;busy=true;selected.clear();selection();clearError();$('manage-status').textContent='正在加载…';
 try{
  let result=await api('/api/jobs?'+new URLSearchParams({...filters,page,page_size:20}));
  const last=Math.max(1,Math.ceil(result.total/20));
  if(page>last){page=last;result=await api('/api/jobs?'+new URLSearchParams({...filters,page,page_size:20}));}
  items=result.items;total=result.total;
  $('manage-table').innerHTML=table(['选择','岗位名称 / 公司','地区','薪资下限 / 元','学历 · 工作性质','职业类别','操作'],items.map(j=>[
   `<input type="checkbox" data-select="${j.id}" aria-label="选择 ${esc(j.title)}">`,`${esc(j.title)}<br><small>${esc(j.company)}</small>`,esc(j.region_name),j.salary_valid?`${number(j.salary_min)} 元以上`:'暂无',`${esc(j.education)} · ${esc(j.job_type)}`,esc(j.job_category),`<button data-delete="${j.id}">删除</button>`]));
  $('manage-table').querySelectorAll('[data-select]').forEach(el=>el.onchange=()=>{const id=Number(el.dataset.select);el.checked?selected.add(id):selected.delete(id);selection();});
  $('manage-table').querySelectorAll('[data-delete]').forEach(el=>el.onclick=()=>remove([Number(el.dataset.delete)]));
  $('manage-page').textContent=`第 ${page} / ${Math.max(1,Math.ceil(total/20))} 页 · 共 ${number(total)} 个岗位`;
  $('manage-status').textContent=Object.keys(filters).length?`已应用 ${Object.keys(filters).length} 个筛选条件；仅删除当前页勾选的岗位`:'显示全部入库岗位；仅删除当前页勾选的岗位';
 }catch(e){items=[];total=0;$('manage-table').textContent='查询失败，请重新查询';$('manage-page').textContent='';error(e);$('manage-status').textContent='加载失败';}
 finally{busy=false;selection();}
}
async function remove(ids){
 if(busy||!ids.length)return;
 const names=items.filter(j=>ids.includes(j.id)).slice(0,3).map(j=>j.title).join('、');
 if(!confirm(`确定删除这 ${ids.length} 个岗位？\n${names}${ids.length>3?' 等':''}\n关联收藏和技能关系将移除；原始采集记录保留。重新导入可恢复岗位，收藏无法恢复。`))return;
 busy=true;selection();clearError();
 try{
  const result=await api('/api/admin/jobs/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_ids:ids})});
  busy=false;await load();$('manage-status').textContent=`已删除 ${result.deleted_count} 个岗位，原始记录已保留。`;
 }catch(e){error(e);}finally{busy=false;selection();}
}
$('manage-search').onsubmit=e=>{e.preventDefault();if(busy)return;filters=Object.fromEntries([...new FormData(e.target)].map(([k,v])=>[k,v.trim()]).filter(([k,v])=>v!==''));page=1;load();};
$('manage-search').onreset=e=>{if(busy){e.preventDefault();return;}filters={};page=1;load();};
$('manage-all').onchange=e=>{selected=new Set(e.target.checked?items.map(j=>j.id):[]);$('manage-table').querySelectorAll('[data-select]').forEach(el=>el.checked=selected.has(Number(el.dataset.select)));selection();};
$('manage-delete').onclick=()=>remove([...selected]);
document.querySelector('[data-view="job-management"]').addEventListener('click',load);
try{
 const options=await api('/api/options');
 for(const [name,values] of [['region',options.regions],['job_category',options.categories],['education',options.educations],['job_type',options.job_types]])document.querySelector(`#manage-search [name="${name}"]`).innerHTML+=values.map(v=>`<option>${esc(v)}</option>`).join('');
}catch(e){error(e);}
