import {$,esc,api,error,table,number,showJSON} from './common.js';
import {bindFavorites} from './favorite-controls.js';
let page=1,loading=false;
async function load(){
 loading=true;$('previous').disabled=$('next').disabled=true;
 try{
 const data=await api('/api/favorites?page='+page+'&page_size=20');
 if(page>1&&!data.items.length){page--;return await load();}
 $('total').textContent=data.total?`已收藏 ${number(data.total)} 个岗位`:'还没有收藏岗位，去岗位分析页面看看吧。';
 $('favorites-table').innerHTML=table(['岗位 / 公司','地区','薪资下限 / 元','操作'],data.items.map(j=>[`${esc(j.title)}<br><small>${esc(j.company)}</small>`,esc(j.region_name),j.salary_valid?`${number(j.salary_min)} 元以上`:'暂无',`<button data-job="${j.id}">查看详情</button> <button data-favorite="${j.id}">已收藏 · 取消</button>`]));
 $('favorites-table').querySelectorAll('[data-job]').forEach(b=>b.onclick=async()=>{try{const j=await api('/api/jobs/'+b.dataset.job);showJSON(j.title,j);}catch(e){error(e);}});
 await bindFavorites($('favorites-table'),load);
 $('page-label').textContent=`${page} / ${Math.max(1,Math.ceil(data.total/20))}`;
 $('previous').disabled=page===1;$('next').disabled=page*20>=data.total;
 }catch(e){error(e);}finally{loading=false;}
}
$('previous').onclick=()=>{if(!loading){page--;load();}};
$('next').onclick=()=>{if(!loading){page++;load();}};
await load();

