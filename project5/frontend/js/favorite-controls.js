import {api} from './common.js';
export async function bindFavorites(container, onChange=()=>{}) {
 const buttons=[...container.querySelectorAll('[data-favorite]')];
 if(!buttons.length)return;
 const user=await api('/api/auth/me');
 const query=new URLSearchParams(); buttons.forEach(b=>query.append('job_ids',b.dataset.favorite));
 const saved=new Set(user?(await api('/api/favorites/status?'+query)).job_ids:[]);
 for(const button of buttons){
  let active=saved.has(Number(button.dataset.favorite));
  const render=()=>{button.textContent=active?'已收藏 · 取消':'☆ 收藏';button.setAttribute('aria-pressed',String(active));};render();
  button.onclick=async()=>{
   if(!user){if(confirm('登录后才能收藏岗位，是否前往登录？'))location.href='/login';return;}
   button.disabled=true;
   try{await api('/api/favorites/'+button.dataset.favorite,{method:active?'DELETE':'PUT'});active=!active;render();await onChange();}
   catch(e){alert(e.message);}finally{button.disabled=false;}
  };
 }
}
